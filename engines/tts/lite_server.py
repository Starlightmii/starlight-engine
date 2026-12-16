#!/usr/bin/env python3
"""Starlight TTS — GSV-TTS-Lite server (:9880 compatible).

Drop-in replacement for the Moonlight GPT-SoVITS server for the routes the rest
of Starlight actually uses, but backed by GSV-TTS-Lite. The GPT-SoVITS tree is
left on disk and unmodified; this file does not import it.

Routes (mirrors engines/tts/server.py for the subset clients use)
----------------------------------------------------------------
    GET  /health              readiness + live metrics
    GET  /config              sampling + model config
    POST /config              hot-update a subset of sampling knobs
    GET  /voices              resident voices
    POST /say                 {text, voice?, play?, file?} -> synth (+play)
    POST /synthesize          {text, voice?, ...} -> raw WAV bytes
    POST /unload              free the model, drop to idle
    POST /preload             load + warm a voice

Notes / deliberate design
-------------------------
* One model load, one worker thread, one request at a time. The RTX 3050 has
  6 GB and ASR + llama.cpp are resident; concurrency here would OOM, not help.
* ``infer`` is blocking GPU work, so it runs in a worker while the HTTP thread
  waits on a lock. Requests are serialised by ``_LOCK`` — that is the
  backpressure mechanism.
* ``ready`` in /health is only true after the canary synthesis has actually
  produced decodable audio on CUDA. A live process is not readiness.
* Never claims OpenAI compatibility.
"""
from __future__ import annotations

import json
import re
import logging
import os
import sys
import threading
import time
import wave
from contextlib import contextmanager
from pathlib import Path
_resource_dir=str(Path(__file__).resolve().parents[1])
if _resource_dir not in sys.path:sys.path.insert(0,_resource_dir)
from gpu_admission import optional_allowed,playback_idle,COLD_MIB,RECOVER_MIB
import speech_behavior as _behavior

logging.basicConfig(
    level=logging.INFO,
    format="[lite-tts] %(levelname)s %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("lite_tts")

HOST = os.environ.get("LITE_TTS_HOST", "127.0.0.1")
PORT = int(os.environ.get("LITE_TTS_PORT", "9880"))
MODELS_DIR = os.environ.get("GSV_MODELS_DIR", str(Path.home() / ".cache/gsv"))
LITE_CHECKOUT = os.environ.get("GSV_LITE_CHECKOUT", str(Path.home() / "Projects/GSV-TTS-Lite"))

# Personas exposed by this engine. Named after voices.yaml personas, NOT the
# internal engine dirs — `moonlight` speaks with the qiqi fine-tune and
# `zero_two` with the hu_tao fine-tune.
#
# `mi` is deliberately ABSENT: in voices.yaml the mi persona is Pocket-only
# (builtin "anna" voice). The old GPT-SoVITS server carried an explicit guard
# that voice="mi" must never speak the Hu Tao checkpoint, because that ckpt
# belongs to the zero_two persona. Exposing it here would resurrect that bug.
PERSONAS: dict[str, dict] = {
    "moonlight": {
        "display": "Moonlight",
        "engine_dir": "qiqi_tts",
        "gpt": "qiqi_web-e50.ckpt",
        "sovits": "qiqi_web_e25_s175.pth",
        "style": "calm, warm, poetic, gentle",
    },
    "zero_two": {
        "display": "Zero Two",
        "engine_dir": "mi_tts",
        "gpt": "hu_tao_web-e50.ckpt",
        "sovits": "hu_tao_web_e25_s475.pth",
        "style": "playful, bold, teasing, affectionate",
    },
}

#: Back-compat aliases so existing callers that pass the old engine names keep
#: working: qiqi -> moonlight. "mi" resolves to zero_two because that is the
#: persona that actually owns the Hu Tao checkpoint.
VOICE_ALIASES = {
    "qiqi": "moonlight",
    "moonlight": "moonlight",
    "zero_two": "zero_two",
    "zerotwo": "zero_two",
    "hu_tao": "zero_two",
    "mi": "zero_two",
}

# The private studio registry is loaded at process startup only when explicitly
# configured. Built-in personas, aliases, and their checkpoint paths stay put.
_CUSTOM_VOICES = {}
if _studio_root := os.environ.get("LITE_TTS_CUSTOM_VOICE_ROOT"):
    try:
        from .voice_studio import discover as _discover_voices
    except ImportError:
        from voice_studio import discover as _discover_voices
    try:
        _CUSTOM_VOICES, _studio_problems = _discover_voices(Path(_studio_root))
        for _problem in _studio_problems:
            logger.warning("custom voice ignored: %s", _problem)
        for _key, _profile in _CUSTOM_VOICES.items():
            PERSONAS[_key] = {"display": _profile.display,
                              "style": ("reference-conditioned voice" if _profile.mode == "reference"
                                        else "custom trained profile; neutral reference")}
            VOICE_ALIASES[_key] = _key
    except (OSError, ValueError) as _exc:
        logger.warning("private custom voices not loaded: %s", _exc)

DEFAULT_VOICE = "moonlight"
HALF = os.environ.get("LITE_TTS_HALF", "1") == "1"
USE_FLASH = HALF  # flash-attn is fp16/bf16-only

#: Where the fine-tuned GPT/SoVITS checkpoints live. These are the SAME files
#: the GPT-SoVITS engine used, so the voice identity is preserved exactly.
HERMES = Path(os.environ.get("STARLIGHT_VOICE_ASSETS", Path.home() / ".hermes/moonlight-tts"))
GPT_WEIGHTS_DIR = HERMES / "GPT_SoVITS/GPT_weights_v2"
SOVITS_WEIGHTS_DIR = HERMES / "GPT_SoVITS/SoVITS_weights_v2"


def _voice_dir(voice: str) -> Path:
    """Resolve a persona (or legacy alias) to its engine directory."""
    key = resolve_voice(voice)
    if key in _CUSTOM_VOICES:
        return _CUSTOM_VOICES[key].folder
    return HERMES / str(PERSONAS[key]["engine_dir"])


def resolve_voice(voice: str | None) -> str:
    """Map any accepted name to a canonical persona key.

    Unknown names resolve to the default rather than 404-ing every caller that
    still says "qiqi"; the response always reports the canonical name.
    """
    if not voice:
        return DEFAULT_VOICE
    key = VOICE_ALIASES.get(str(voice).strip().lower())
    return key if key in PERSONAS else DEFAULT_VOICE

_LOCK = threading.RLock()
_STATE = {
    "model": None,
    "ready": False,
    "loading": False,
    "error": None,
    "voices_loaded": [],
    # Per-persona enable intent (mirrors the old /voice-state contract).
    "enabled": dict.fromkeys(PERSONAS, True),
    "canary": None,
    "synth_count": 0,
    "last_synth_s": None,
    "started": time.time(),
    "dtype": "float16" if HALF else "float32",
}


def _cfg_for(voice: str) -> dict:
    """Read a persona's config.yaml (yaml-free: these files are flat scalars)."""
    out: dict[str, object] = {}
    profile = _CUSTOM_VOICES.get(resolve_voice(voice))
    if profile is not None:
        return {"ref_text": profile.ref_text, "ref_language": profile.ref_language}
    p = _voice_dir(voice) / "config.yaml"
    try:
        for line in p.read_text().splitlines():
            if not line or line.startswith((" ", "#", "-")) or ":" not in line:
                continue
            k, _, v = line.partition(":")
            v = v.split("#")[0].strip().strip("'\"")
            if v == "":
                continue
            out[k.strip()] = v
    except Exception as e:  # noqa: BLE001
        logger.warning("could not read %s: %s", p, e)
    return out


def _ckpt_for(voice: str) -> tuple[str, str]:
    """Resolve (gpt_ckpt, sovits_pth) — the CUSTOM trained weights.

    Uses the persona's declared checkpoint names, which are the very same files
    the GPT-SoVITS engine served, so voice identity is preserved exactly. A
    stock pretrained voice is a different speaker, so any fallback is loud.
    """
    key = resolve_voice(voice)
    if profile := _CUSTOM_VOICES.get(key):
        # The current Lite loader only treats directories as safetensors bundles.
        # Never pass a raw .ckpt or .pth to the custom-profile code path.
        profile.verify()
        if profile.mode == "reference":
            return _ckpt_for(profile.base_voice)
        return str(profile.folder / "gpt"), str(profile.folder / "sovits")
    gpt = GPT_WEIGHTS_DIR / str(PERSONAS[key]["gpt"])
    sov = SOVITS_WEIGHTS_DIR / str(PERSONAS[key]["sovits"])

    for checkpoint in (gpt, sov):
        if not checkpoint.is_file():
            raise FileNotFoundError(f"Missing {key} voice checkpoint: {checkpoint}")
    return str(gpt), str(sov)


def _load_voice(voice: str):
    """Load the Lite engine bound to one persona's custom checkpoints."""
    key = resolve_voice(voice)
    cfg = _cfg_for(key)
    ref = _voice_dir(key) / "ref_audio/ref.wav"
    ref_text = str(cfg.get("ref_text") or "i forgot my umbrella again")
    gpt_ckpt, sovits_pth = _ckpt_for(voice)
    logger.info("loading %s (dtype=%s flash=%s)", voice, _STATE["dtype"],
                USE_FLASH)
    logger.info("  gpt=%s", Path(gpt_ckpt).name)
    logger.info("  sovits=%s", Path(sovits_pth).name)
    from gsv_tts import TTS

    cache = Path(MODELS_DIR)
    for dirname in ("chinese-hubert-base", "g2p", "sv"):
        if not (cache / dirname).is_dir():
            raise FileNotFoundError(f"Missing GSV base assets in {cache / dirname}")
    tts = TTS(device="cuda", models_dir=cache, dtype=_STATE["dtype"], use_flash_attn=USE_FLASH)
    tts.load_gpt_model(gpt_ckpt)
    tts.load_sovits_model(sovits_pth)
    return tts, ref, ref_text


def _close_tts_stream(model) -> None:
    """Close the TTS instance's sounddevice OutputStream, if any.

    STREAM LEAK FIX (2026-10-18). gsv_tts.TTS.__init__ opens an
    sd.OutputStream inside its AudioQueue, and nothing ever closes it.
    The server never plays through that stream (it writes its own WAV and
    the PlaybackCoordinator plays via paplay), so every dropped TTS
    instance leaked one silent PipeWire/ALSA client plus threads: voice
    switches had piled up 47 stuck sink-inputs and 164 threads.
    """
    if model is None:
        return
    try:
        aq = getattr(model, "audio_queue", None)
        stream = getattr(aq, "stream", None) if aq is not None else None
        if stream is not None:
            try:
                stream.abort(ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass
            stream.close(ignore_errors=True)
    except Exception as e:  # noqa: BLE001
        logger.debug("close tts stream: %s", e)


def _sample_kwargs(voice: str) -> dict:
    """Sampling params, taken from the voice config so behaviour is preserved."""
    cfg = _cfg_for(voice)
    return {
        "top_k": int(float(cfg.get("top_k") or 5)),
        "top_p": float(cfg.get("top_p") or 0.9),
        "temperature": float(cfg.get("temperature") or 0.9),
        "repetition_penalty": float(cfg.get("repetition_penalty") or 1.2),
        "speed": float(cfg.get("speed_factor") or 1.15),
    }


def _to_pcm(out) -> tuple[bytes, int]:
    """Normalise Lite's result into (int16 mono PCM, sample_rate).

    ``TTS.infer`` returns an ``AudioClip`` (Player.py) holding float32
    ``audio_data`` in [-1, 1] plus ``samplerate`` — not a tensor or tuple.
    """
    import numpy as np

    sr = 32000
    if hasattr(out, "audio_data"):          # gsv_tts.Player.AudioClip
        sr = int(getattr(out, "samplerate", sr) or sr)
        out = out.audio_data
    elif isinstance(out, tuple):
        if len(out) == 2 and isinstance(out[1], int):
            out, sr = out
        else:
            out = out[0]
    if isinstance(out, dict):
        sr = int(out.get("sample_rate", sr))
        out = next((out[k] for k in ("audio","waveform","data") if out.get(k) is not None), None)
    if out is not None and hasattr(out, "detach"):
        out = out.detach().cpu().numpy()
    if out is None:
        raise RuntimeError("TTS produced no audio")
    arr = np.asarray(out)
    if not arr.size or not np.isfinite(arr).all():
        raise RuntimeError("TTS produced empty or nonfinite audio")
    if arr.ndim > 1:
        arr = arr.reshape(-1)
    if arr.dtype.kind == "f":
        # AudioClip audio_data is float in [-1, 1]; ints may already be scaled.
        peak = float(np.max(np.abs(arr))) if arr.size else 0.0
        if peak <= 1.5:
            arr = arr * 32767.0
    arr = np.clip(arr, -32768, 32767).astype(np.int16)
    return arr.tobytes(), sr


def _speech_chunks(text: str, limit: int = 96) -> list[str]:
    """Bound each inference's token/attention growth; keep text in order."""
    text = " ".join(text.split())
    if not text:
        return []
    chunks = []
    while len(text) > limit:
        # Prefer punctuation then whitespace. Avoid breaking ordinary words.
        match = list(re.finditer(r"[.!?;,:](?:\s+|$)",text[:limit+1]))
        cut = match[-1].end() if match and match[-1].end() >= limit//3 else text.rfind(" ",0,limit+1)
        if cut <= 0:
            after = text.find(" ",limit)
            cut = after if after > 0 else len(text)
        chunks.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        chunks.append(text)
    return chunks


def _is_cuda_oom(exc: Exception) -> bool:
    return ("out of memory" in str(exc).lower() and "cuda" in str(exc).lower()) or type(exc).__name__ == "OutOfMemoryError"


def _infer_one(tts, text: str, args: dict):
    # Keep the failed generator/tensor frames outside the retry scope.
    try:
        return _to_pcm(tts.infer(text=text, **args)), None
    except Exception as exc:
        if not _is_cuda_oom(exc):
            raise
        return None, str(exc)


def _infer_bounded(tts, text: str, args: dict, cancelled=lambda:False):
    parts, sr = [], None
    pending = _speech_chunks(text)
    retries = 0
    while pending:
        if cancelled():
            return b"", 32000
        segment = pending.pop(0)
        result, error = _infer_one(tts, segment, args)
        if error is not None:
            import gc
            import torch
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            retries += 1
            if retries > 8:
                raise RuntimeError("CUDA memory exhausted during speech synthesis")
            smaller = _speech_chunks(segment, max(24,len(segment)//2))
            if len(smaller) <= 1:
                if retries > 1:
                    raise RuntimeError("CUDA memory exhausted even for short speech")
                smaller = [segment]
            logger.warning("CUDA memory pressure; retrying %d characters as %d chunks",len(segment),len(smaller))
            _STATE["oom_retries"] = _STATE.get("oom_retries",0)+1
            pending = smaller + pending
            continue
        pcm, rate = result
        if sr is not None and sr != rate:
            raise RuntimeError("TTS sample rate changed during one utterance")
        sr = rate
        if parts:
            parts.append(b"\x00" * (int(sr * .055) * 2))
        parts.append(pcm)
    return b"".join(parts), sr or 32000


def _write_wav(path: Path, pcm: bytes, sr: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm)


def _canary(tts, ref: Path, ref_text: str, voice: str) -> dict:
    """Prove CUDA inference actually works before declaring ready."""
    t0 = time.perf_counter()
    out = tts.infer(
        spk_audio_path=str(ref), prompt_audio_path=str(ref),
        prompt_audio_text=ref_text, text="Ready.",
        text_language="en",
        prompt_language=str(_cfg_for(voice).get("ref_language") or "en"),
        **_sample_kwargs(voice),
    )
    pcm, sr = _to_pcm(out)
    return {
        "ok": len(pcm) > 0,
        "bytes": len(pcm),
        "sample_rate": sr,
        "seconds": round(len(pcm) / 2 / max(sr, 1), 3),
        "took_s": round(time.perf_counter() - t0, 3),
    }


def _release_previous_voice(keep: str) -> None:
    """Drop the previously resident model before loading another voice.

    RAM LEAK FIX (2026-10-18). Loading zero_two after qiqi grew RSS from
    ~2.6 GiB to 8.5 GiB and never came back: the old engine stayed
    referenced by the cached speaker-audio/SDK state and the torch CUDA
    graph pools were never released. With 23 GiB of RAM and zram already at
    14 GiB that starved the whole box (546 MiB available). Release before
    switching, and never hold two voices at once.
    """
    prev = [v for v in (_STATE.get("voices_loaded") or []) if v != keep]
    if not prev and _STATE.get("model") is not None and keep != _STATE.get("current_voice"):
        prev = [_STATE.get("current_voice") or "previous"]
    if not prev:
        return
    _close_tts_stream(_STATE.get("model"))
    _STATE.update(model=None, ready=False, voices_loaded=[], current_voice=None)
    _STATE.pop("sdk", None)
    try:
        import gc
        import torch
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            torch.cuda.synchronize()
    except Exception as e:  # noqa: BLE001
        logger.warning("release previous voice: %s", e)
    logger.info("released previous voice %s before loading %s", prev, keep)


def ensure_loaded(voice: str = DEFAULT_VOICE) -> dict:
    """Load + canary once. Idempotent; raises on failure.

    THE CACHE KEY MUST BE CANONICAL (2026-10-22, the 12 GB leak).

    `_STATE["voices_loaded"]` holds canonical persona keys ("moonlight",
    "zero_two") — `resolve_voice` maps every accepted spelling onto one.
    But the callers disagree about which spelling they pass:

      * `/say` canonicalizes   → ensure_loaded("moonlight")
      * `/preload` does NOT    → ensure_loaded("qiqi")

    So the cache check `voice in _STATE["voices_loaded"]` was True for the
    /say path and False for the /preload path — and the two paths
    ALTERNATED, each one unloading the other's model and loading its own.
    Every reply therefore reloaded the weights: 1,373 loads in 31 hours
    (679 moonlight + 678 qiqi), each leaking ~80 MiB of host memory that
    torch never returned → 12 GB gone and the box thrashing.

    Canonicalizing HERE — once, at the single choke point every caller
    passes through — makes the cache key the same for every spelling, so
    the model loads once and stays.
    """
    voice = resolve_voice(voice)
    with _LOCK:
        if _STATE["ready"] and voice in _STATE["voices_loaded"]:
            return {"ok": True, "cached": True}
        _STATE["loading"] = True
        tts = None
        try:
            _release_previous_voice(voice)
            tts, ref, ref_text = _load_voice(voice)
            can = _canary(tts, ref, ref_text, voice)
            if not can["ok"]:
                raise RuntimeError("canary produced no audio")
            _STATE.update(model=tts, ready=True, error=None, canary=can,
                          voices_loaded=[voice], current_voice=voice)
            logger.info("ready: %s %s", voice, can)
            return {"ok": True, "cached": False, "canary": can}
        except Exception as e:  # noqa: BLE001
            _close_tts_stream(tts)
            _STATE.update(ready=False, error=f"{type(e).__name__}: {e}")
            logger.exception("load failed")
            raise
        finally:
            _STATE["loading"] = False


# --------------------------------------------------------------------- HTTP
from http.server import BaseHTTPRequestHandler  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent / "output"

_SAMPLE_OVERRIDE: dict[str, dict] = {}
_BEHAVIOR_OVERRIDE: dict[str, dict] = {}
_BEHAVIOR_LOCK=threading.RLock()

def _behavior_defaults(voice):
    with _BEHAVIOR_LOCK:
        return {"emotion":"auto" if _EMOTION_ON else "neutral","delivery":"conversational",**_BEHAVIOR_OVERRIDE.get(voice,{})}

def _behavior_snapshot():
    return {"supported_emotions":list(_behavior.EMOTIONS),"deliveries":list(_behavior.DELIVERIES),"speed_range":[.65,1.6],"defaults":{v:_behavior_defaults(v) for v in PERSONAS},"persistence":"process","last":_STATE.get("last_emotion")}


# ── Emotion Engine wiring ────────────────────────────────────────────────────
# Enabled by default. Set MOONLIGHT_EMOTION=0 to force the neutral reference.
_EMOTION_ON = os.environ.get("MOONLIGHT_EMOTION", "1") != "0"
_STATE.setdefault("last_emotion", None)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import playback as _pb  # noqa: E402
from prepared_pcm import PreparedPCM,eligible_text,fingerprint
_PREPARE_ENABLED = os.environ.get("STARLIGHT_EXPERIMENTAL_SPEECH_PREPARE")=="1"
_PREPARED = PreparedPCM()
_COORD = _pb.coordinator()
_UNORDERED = "_unordered"
_TURN_LOCK = threading.Lock()
_turn_id = time.time_ns()
_prepare_attempt_turn = None
_speech_started_turn = None
_preload_attempt_turn = None


def _advance_turn():
    global _turn_id
    with _TURN_LOCK:
        _turn_id += 1
        _PREPARED.clear()
        _COORD.cancel()
        return _turn_id
@contextmanager
def _speech_lock(prepare):
    acquired=_LOCK.acquire(blocking=not prepare)
    try:yield acquired
    finally:
        if acquired:_LOCK.release()

def _cuda_free_mib():
    try:
        import torch
        if torch.cuda.is_available():
            return int(torch.cuda.mem_get_info()[0]//1048576)
    except Exception:pass
    return None


def _speculative_preload(voice,turn):
    """Nonblocking admission; no retries, no audio, no stale queued swaps."""
    global _preload_attempt_turn
    with _speech_lock(True) as acquired:
        if not acquired:return {"status":"busy","ok":False}
        if type(turn) is not int:return {"status":"invalid_turn","ok":False}
        with _TURN_LOCK:
            if turn!=_turn_id:return {"status":"cancelled","ok":False}
            if _speech_started_turn==turn or _preload_attempt_turn==turn:
                return {"status":"superseded","ok":False}
        if not _STATE["enabled"].get(voice,False):return {"status":"disabled","ok":False}
        if _STATE["ready"] and voice in _STATE["voices_loaded"]:
            return {"status":"resident","ok":True,"cached":True}
        if not playback_idle(_COORD.snapshot()):
            return {"status":"busy","ok":False}
        free=_cuda_free_mib()
        if not optional_allowed("cold",free):
            return {"status":"resource_deferred","ok":False,"free_mib":free}
        with _TURN_LOCK:
            if turn!=_turn_id or _speech_started_turn==turn:return {"status":"cancelled","ok":False}
            _preload_attempt_turn=turn
        try:
            receipt=ensure_loaded(voice)
            return {**receipt,"status":"loaded","voice":voice}
        except Exception:
            # A started native load cannot be interrupted safely; the normal
            # required speech path may recover on its own. No speculative retry.
            return {"status":"error","ok":False}


def _prepared_key(turn,voice,text,tts,args):
    # Include actual synthesis parameters, resident model and reference
    # revisions so a config or reference change cannot reuse old audio.
    refs=[]
    for field in ("spk_audio_path","prompt_audio_path"):
        try:
            st=Path(args[field]).stat()
            refs.append((st.st_ino,st.st_size,st.st_mtime_ns))
        except OSError:
            return None
    return fingerprint(turn,voice,text,[id(tts),args,refs])

_SUPPORTED_EMOTIONS = ("neutral", "warm", "happy", "playful", "curious",
                       "concerned", "serious", "excited")
_ENGINE = None


def _get_planner():
    global _ENGINE
    if _ENGINE is None:
        # 2026-10-19: emotion_engine lives in THIS repo (engines/voice), not in
        # the GSV-TTS-Lite checkout — the old REPO/engines/voice path never
        # existed there, so every planning call silently fell back to neutral.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "voice"))
        from emotion_engine import get_planner as _gp
        _ENGINE = _gp()
    return _ENGINE


def _resolve_for_tts(plan):
    from emotion_engine import resolve_for_tts as _r
    return _r(plan)


class Handler(BaseHTTPRequestHandler):
    server_version = "starlight-lite-tts/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002 - matches base class
        logger.info("%s %s", self.address_string(), format % args)

    # ---------------------------------------------------------- helpers
    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            logger.debug("client disconnected before response")

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    # ------------------------------------------------------------- GET
    def do_GET(self) -> None:  # noqa: N802
        p = self.path.split("?")[0]
        if p == "/health":
            free = _cuda_free_mib()
            self._json(200, {
                "status": "ok" if _STATE["ready"] else (
                    "loading" if _STATE["loading"] else "idle"),
                "ready": _STATE["ready"],
                "engine": "gsv_lite",
                "speculative_preload_guard": True,
                "optional_gpu_thresholds_mib": {"cold":COLD_MIB,"prepare":RECOVER_MIB},
                "voices_loaded": _STATE["voices_loaded"],
                "voice_count": len(_STATE["voices_loaded"]),
                # 2026-10-22: the engine speaks VOICE ids ("qiqi") and this
                # server speaks CANONICAL keys ("moonlight"). Publishing the
                # alias map lets a caller translate without hard-coding the
                # server's vocabulary (the sibling-eviction path needed it).
                "voice_aliases": dict(VOICE_ALIASES),
                "playback": _COORD.snapshot(),
                "emotion_engine": {
                    "enabled": _EMOTION_ON,
                    "supported": list(_SUPPORTED_EMOTIONS),
                    "last": _STATE.get("last_emotion"),
                },
                "degraded": bool(_STATE["error"]),
                "error": _STATE["error"],
                "canary": _STATE["canary"],
                "dtype": _STATE["dtype"],
                "flash_attn": USE_FLASH,
                "cuda_free_mb": free,
                "synth_count": _STATE["synth_count"],
                "synth_failures": _STATE.get("synth_failures",0),
                "oom_retries": _STATE.get("oom_retries",0),
                "last_synth_error": _STATE.get("last_synth_error"),
                "last_synth_s": _STATE["last_synth_s"],
                "uptime_s": round(time.time() - _STATE["started"], 1),
                "port": PORT,
            })
            return
        if p == "/behavior":
            self._json(200,_behavior_snapshot())
            return
        if p == "/config":
            self._json(200, {
                "engine": "gsv_lite",
                "dtype": _STATE["dtype"],
                "is_half": HALF,
                # Lite has no separate streaming toggle: infer_stream always
                # yields chunks. Reported as the real capability, not a switch.
                "streaming_capable": True,
                "prepared_speech": _PREPARE_ENABLED,
                "streaming_mode": False,
                "playback_granularity": "sentence",
                "auto_emotion": _EMOTION_ON,
                "behavior": _behavior_snapshot(),
                "voices_loaded": _STATE["voices_loaded"],
                "voices_enabled": _STATE["enabled"],
                "personas": list(PERSONAS),
                "sampling": {v: {**_sample_kwargs(v),**_SAMPLE_OVERRIDE.get(v,{})} for v in PERSONAS},
                "models_dir": MODELS_DIR,
            })
            return
        if p == "/voice-state":
            self._json(200, {"enabled": dict(_STATE["enabled"]),
                             "loaded": list(_STATE["voices_loaded"])})
            return
        if p == "/voices":
            self._json(200, {
                "voices": list(PERSONAS),
                "loaded": _STATE["voices_loaded"],
                "personas": {k: {"display": v["display"],
                                 "style": v["style"]}
                             for k, v in PERSONAS.items()},
            })
            return
        if p == "/turn":
            self._json(200, {"turn_id": _turn_id})
            return
        if p == "/playing":
            # Playback truth for the voice loop's tts_wait_done(), sysmon's
            # idle check and the barge-in latch watchdog. ADDED 2026-10-18:
            # this route never existed on the Lite server, so every
            # tts_wait_done poll got a 404, the HTTPError was swallowed by
            # its broad except and it slept 0.2s until its FULL timeout —
            # a 2-second sentence "played" for 60-68s with
            # barge_in.is_playing=True, which suppresses EVERY wake trigger.
            # That was the live "she stopped listening after replying" bug.
            snap = _COORD.snapshot()
            pending = sum((snap.get("pending") or {}).values())
            busy = bool(snap.get("busy"))
            playing = busy or pending > 0 or bool(snap.get("waiting_gap"))
            self._json(200, {
                "playing": playing,
                "busy": busy,
                "pending_segments": pending,
                "waiting_gap": bool(snap.get("waiting_gap")),
                "active_turn": snap.get("active_turn"),
                # poll hint: while playing we cannot know the remaining time
                # precisely, 0.2s keeps the poll responsive without hammering
                "remaining_s": 0.2 if playing else 0.0,
            })
            return
        self._json(404, {"error": "not found", "path": p})

    # ------------------------------------------------------------ POST
    def do_POST(self) -> None:  # noqa: N802
        global _prepare_attempt_turn, _speech_started_turn
        p = self.path.split("?")[0]
        body = self._body()
        requested_voice = str(body.get("voice") or "").strip().lower()
        if requested_voice.startswith("custom_") and requested_voice not in _CUSTOM_VOICES:
            self._json(404, {"ok": False, "error": "custom voice not registered"})
            return

        if p == "/behavior":
            voice=resolve_voice(body.get("voice"))
            try:
                if voice not in PERSONAS:raise ValueError("behavior profiles require a built-in persona")
                if set(body)-{"voice","emotion","delivery","speed","reset"}:raise ValueError("unknown behavior field")
                if "reset" in body and type(body["reset"]) is not bool:raise ValueError("reset must be boolean")
                update=_behavior.validate(body,defaults=True)
                if not update and body.get("reset") is not True:raise ValueError("no behavior changes")
                if not _EMOTION_ON and update.get("emotion") not in (None,"neutral"):raise ValueError("emotion engine disabled at startup")
            except ValueError as exc:
                self._json(400,{"ok":False,"error":str(exc)})
                return
            with _BEHAVIOR_LOCK:
                if body.get("reset"):_BEHAVIOR_OVERRIDE.pop(voice,None)
                _BEHAVIOR_OVERRIDE.setdefault(voice,{}).update(update)
                current=_behavior_defaults(voice)
            _PREPARED.clear()
            self._json(200,{"ok":True,"applied":update,"voice":voice,"current":current,"persistence":"process"})
            return
        if p == "/config":
            voice = resolve_voice(body.get("voice"))
            allowed = {"top_k", "top_p", "temperature",
                       "repetition_penalty", "speed"}
            upd = {k: body[k] for k in body if k in allowed}
            if upd:
                try:
                    ranges={"top_k":(1,100),"top_p":(.01,1),"temperature":(.05,2),"repetition_penalty":(.5,2),"speed":(.65,1.6)}
                    for k,value in upd.items():
                        _behavior.number(value,*ranges[k])
                        if k=="top_k" and type(value) is not int:raise ValueError("top_k must be integer")
                except ValueError as exc:
                    self._json(400,{"ok":False,"error":str(exc)})
                    return
                _SAMPLE_OVERRIDE.setdefault(voice, {}).update(upd)
                _PREPARED.clear()
                self._json(200, {"ok": True, "applied": upd, "voice": voice})
                return
            # Non-sampling switches: accept the toggle-shaped payloads the TUI
            # sends, and report them as read-only capabilities rather than
            # pretending they were applied. dtype/streaming are set at load.
            ignored = {k: body[k] for k in ("is_half", "streaming_mode",
                                            "auto_emotion") if k in body}
            if ignored:
                self._json(200, {
                    "ok": True, "applied": {}, "ignored": ignored,
                    "read_only": sorted(ignored),
                    "note": ("dtype/streaming are fixed when the model loads; "
                             "Use /behavior for delivery and emotion defaults. Restart "
                             "with LITE_TTS_HALF=0|1 to change dtype."),
                    "current": {"is_half": HALF, "dtype": _STATE["dtype"]},
                })
                return
            self._json(400, {"error": "no known knobs",
                             "allowed": sorted(allowed)})
            return

        if p in ("/voice/enable", "/voice/disable"):
            want_on = p.endswith("enable")
            voice = resolve_voice(body.get("voice"))
            _STATE["enabled"][voice] = want_on
            _PREPARED.clear()
            if not want_on and voice in _STATE["voices_loaded"]:
                _STATE["voices_loaded"] = [v for v in _STATE["voices_loaded"]
                                           if v != voice]
            logger.info("voice %s -> %s", voice, "on" if want_on else "off")
            self._json(200, {"ok": True, "voice": voice, "enabled": want_on,
                             "enabled_map": dict(_STATE["enabled"]),
                             "loaded": list(_STATE["voices_loaded"])})
            return

        if p in ("/begin_turn", "/stop"):
            self._json(200, {"ok": True, "turn_id": _advance_turn(), "stopped": p == "/stop"})
            return

        if p == "/preload":
            # canonicalize here too: the response reports the voice the
            # engine actually holds, so a caller that asked for "qiqi"
            # learns the key is "moonlight"
            voice = resolve_voice(body.get("voice"))
            if body.get("speculative") is True:
                self._json(200,_speculative_preload(voice,body.get("turn_id")))
                return
            try:
                r = ensure_loaded(voice)
                self._json(200, {"ok": True, "voice": voice, **r})
            except Exception as e:  # noqa: BLE001
                self._json(500, {"ok": False, "error": f"{type(e).__name__}: {e}"})
            return

        if p == "/playback/cancel":
            # Barge-in / page change: stop the real player and drop the
            # queue. Without this, UI state reset while audio kept playing.
            target = body.get("turn_id")
            with _TURN_LOCK:
                global _turn_id
                if target is None or str(target) == str(_turn_id):
                    _turn_id += 1
                    _PREPARED.clear()
                _COORD.cancel(None if target is None else str(target))
            self._json(200, {"ok": True, "playback": _COORD.snapshot()})
            return

        if p == "/playback":
            self._json(200, {"ok": True, "playback": _COORD.snapshot()})
            return

        if p == "/unload":
            with _LOCK:
                _PREPARED.clear()
                _close_tts_stream(_STATE.get("model"))
                _STATE.update(model=None, ready=False, voices_loaded=[],
                              canary=None)
                try:
                    import torch
                    torch.cuda.empty_cache()
                except Exception as e:  # noqa: BLE001
                    logger.debug("empty_cache failed: %s", e)
            self._json(200, {"ok": True, "unloaded": True})
            return

        if p in ("/say", "/synthesize"):
            text = str(body.get("text") or "").strip()
            voice = resolve_voice(body.get("voice"))
            if not text:
                self._json(400, {"error": "text required"})
                return
            want_play = bool(body.get("play"))
            want_file = bool(body.get("file", True))
            _turn = body.get("turn_id")
            _turn = None if _turn is None else str(_turn)
            prepare=body.get("prepare") is True
            if prepare and (not _PREPARE_ENABLED or p!="/say" or want_play or want_file
                            or _turn is None or not _turn.isdigit()
                            or body.get("seq") is not None or body.get("emotion")
                            or not eligible_text(text)):
                self._json(400,{"status":"rejected","prepared":False})
                return
            try:
                raw_seq=body.get("seq")
                if raw_seq is None:
                    _seq=None
                elif type(raw_seq) is int or (isinstance(raw_seq,str) and raw_seq.isdecimal() and len(raw_seq)<=9):
                    _seq=int(raw_seq)
                    if not 0<=_seq<=999999999:
                        raise ValueError("sequence out of range")
                else:
                    raise ValueError("invalid sequence")
            except (TypeError, ValueError):
                self._json(400,{"error":"seq must be a nonnegative integer"})
                return
            # Accept explicit logical controls only, never reference paths.
            # Persona is bound to the selected checkpoint, not caller input.
            try:
                if body.get("emotion") in ("none","neutral_off",""):
                    body={**body,"emotion":"neutral"}
                requested=_behavior.validate(body)
            except ValueError as exc:
                self._json(400,{"ok":False,"error":str(exc)})
                return
            behavior={**_behavior_defaults(voice),**requested}
            emo_requested=behavior["emotion"]
            emo_persona=voice
            emo_intensity=behavior.get("intensity")
            emo_confidence=behavior.get("confidence")
            delivery=behavior["delivery"]
            # Fence ALL already admitted playback requests against a
            # global stop, including unsequenced/backchannel speech.
            # Numeric managed turns additionally retain the original
            # server-issued generation check.
            with _TURN_LOCK:
                request_epoch = _turn_id

            def stale_speech_locked():
                if not (want_play or prepare):
                    return False
                if request_epoch != _turn_id:
                    return True
                if _turn is not None and _turn.isdigit():
                    return int(_turn) != _turn_id
                return _turn is not None and _COORD.is_cancelled(_turn)

            t0 = time.perf_counter()
            prepared_hit=False
            try:
                with _speech_lock(prepare) as acquired:
                    if not acquired:
                        self._json(200,{"status":"busy","prepared":False})
                        return
                    # A canceled sentence waiting for the GPU must not synthesize
                    # after a new turn has started. The enqueue check below is
                    # still required for cancellations during active inference.
                    if want_play or prepare:
                        with _TURN_LOCK:
                            stale = stale_speech_locked()
                            already_started = (_prepare_attempt_turn==_turn_id or
                                               _speech_started_turn==_turn_id)
                            if not stale and _turn is not None and _turn.isdigit():
                                if prepare and _PREPARE_ENABLED and not already_started:
                                    _prepare_attempt_turn=_turn_id
                                elif want_play:
                                    _speech_started_turn=_turn_id
                        if stale:
                            self._json(200, {"status": "cancelled", "voice": voice,
                                             "played": False, "queued": False})
                            return
                        if prepare and already_started:
                            self._json(200,{"status":"superseded","prepared":False})
                            return
                    if prepare:
                        # Speculative work must not consume the final VRAM
                        # reserve needed for the primary realtime pipeline.
                        if not optional_allowed("prepare",_cuda_free_mib()):
                            self._json(200,{"status":"resource_deferred","prepared":False})
                            return
                        # Never load/swap a model or wait behind another
                        # synthesis for an optional optimization.
                        if (not _STATE["ready"] or _STATE["model"] is None
                                or voice not in _STATE["voices_loaded"]
                                or not _STATE["enabled"].get(voice,False)):
                            self._json(200,{"status":"cold","prepared":False})
                            return
                    else:
                        try:
                            ensure_loaded(voice)
                        except Exception as exc:
                            self._json(503, {"ok": False, "error": f"engine not ready: {exc}"})
                            return
                    tts = _STATE["model"]
                    ref = _voice_dir(voice) / "ref_audio/ref.wav"
                    cf = _cfg_for(voice)
                    kw = _sample_kwargs(voice)
                    kw.update(_SAMPLE_OVERRIDE.get(voice, {}))
                    kw["speed"]=_behavior.effective_speed(kw.get("speed",1.15),delivery,behavior.get("speed"))
                    # EMOTION ENGINE (2026-10-18). spk_audio_path ALWAYS stays
                    # the persona's own clip - emotion only ever swaps the
                    # STYLE reference, never the speaker. Any planning or
                    # resolution failure falls back to the neutral profile
                    # rather than failing the request.
                    emo_plan = None
                    if _EMOTION_ON and not prepare and voice in PERSONAS and emo_requested!="neutral":
                        try:
                            _planner = _get_planner()
                            emo_plan = _planner.plan(
                                text, persona_id=emo_persona,
                                requested_emotion=None if emo_requested=="auto" else emo_requested,
                                intensity=emo_intensity,
                                confidence=emo_confidence)
                            if emo_plan.emotion=="neutral":
                                # Neutral matches the actual default voice
                                # reference, including prepared PCM identity.
                                style_ref=ref
                                style_txt=str(cf.get("ref_text") or "i forgot my umbrella again")
                            else:
                                _res = _resolve_for_tts(emo_plan)
                                style_ref = Path(_res["prompt_audio_path"])
                                style_txt = _res["prompt_audio_text"]
                        except Exception as _ee:  # noqa: BLE001
                            logger.warning("emotion fallback: %s",type(_ee).__name__)
                            emo_plan = None
                            style_ref, style_txt = ref, str(
                                cf.get("ref_text") or "i forgot my umbrella again")
                    else:
                        style_ref = ref
                        style_txt = str(cf.get("ref_text")
                                        or "i forgot my umbrella again")
                    if not prepare:
                        meta=(emo_plan.to_dict() if emo_plan else
                              {"emotion":"neutral","style_profile_id":f"{voice}.neutral",
                               "fallback_reason":"neutral reference or unavailable style"})
                        meta.pop("text",None)
                    def cancelled():
                        with _TURN_LOCK:
                            return stale_speech_locked()
                    args = dict(spk_audio_path=str(ref),
                                prompt_audio_path=str(style_ref),
                                prompt_audio_text=str(style_txt),
                                text_language="en",
                                prompt_language=str(cf.get("ref_language") or "en"), **kw)
                    key=None
                    if _PREPARE_ENABLED and not requested and (emo_plan is None or emo_plan.emotion=="neutral") and eligible_text(text) and (
                            prepare or (p=="/say" and want_play and not want_file and
                                        _turn is not None and _turn.isdigit() and _seq is not None and _seq>=0)):
                        key=_prepared_key(_turn,voice,text,tts,args)
                    if prepare:
                        if key is None or cancelled():
                            self._json(200,{"status":"skipped","prepared":False})
                            return
                        # One short inference only. No OOM retries for
                        # speculative work, no files, no playback, no text logs.
                        result,error=_infer_one(tts,text,args)
                        if error or result is None:
                            self._json(200,{"status":"unavailable","prepared":False})
                            return
                        pcm,sr=result
                        with _TURN_LOCK:
                            stored=(int(_turn)==_turn_id and _PREPARED.put(key,pcm,sr))
                        self._json(200,{"status":"prepared" if stored else "skipped",
                                        "prepared":bool(stored),"synth_time_s":round(time.perf_counter()-t0,3)})
                        return
                    managed_commit=(_PREPARE_ENABLED and p=="/say" and want_play
                                    and _turn is not None and _turn.isdigit())
                    ready=_PREPARED.take(key) if managed_commit else None
                    if ready is not None:
                        pcm,sr=ready
                        prepared_hit=True
                    else:
                        pcm, sr = _infer_bounded(tts, text, args, cancelled)
                    if cancelled():
                        self._json(200, {"status":"cancelled","voice":voice,"played":False})
                        return
                    if not pcm:
                        raise RuntimeError("TTS returned no audio")
                    _STATE["last_synth_error"] = None
                    _STATE["last_emotion"]={**meta,"voice":voice,"delivery":delivery,"speed":kw["speed"]}
            except Exception as e:  # noqa: BLE001
                if prepare:
                    logger.warning("optional preparation failed: %s",type(e).__name__)
                    self._json(200,{"status":"unavailable","prepared":False})
                    return
                logger.exception("synth failed")
                _STATE["last_synth_error"] = f"{type(e).__name__}: {e}"
                _STATE["synth_failures"] = _STATE.get("synth_failures",0)+1
                self._json(500, {"ok": False,
                                 "error": f"{type(e).__name__}: {e}"})
                return
            dt = round(time.perf_counter() - t0, 3)
            _STATE["synth_count"] += 1
            _STATE["last_synth_s"] = dt

            if p == "/synthesize":
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(44 + len(pcm)))
                self.end_headers()
                import io
                buf = io.BytesIO()
                with wave.open(buf, "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(sr)
                    w.writeframes(pcm)
                self.wfile.write(buf.getvalue())
                return

            # 2026-10-19: journal the /say text so moonlight-memory-sync can
            # keep appending spoken utterances to the vault (the legacy server
            # logged "Frontend processed text" for the same purpose).
            logger.info("say [%s]: %s", voice, text)

            fpath = ""
            if want_file or want_play:
                folder = OUT_DIR if want_file else OUT_DIR / ".playback"
                fpath = str(folder / f"lite_speech_{time.time_ns()}.wav")
                try:
                    _write_wav(Path(fpath), pcm, sr)
                except OSError as e:
                    self._json(507, {"ok":False,"error":f"audio output failed: {e}"})
                    return
            # ORDERED PLAYBACK (2026-10-18): the client synthesises a turn's
            # sentences in PARALLEL and passes turn_id+seq. Previously every
            # /say spawned its own DETACHED paplay, so sentences raced each
            # other to the sink (first/last audible at once) and nothing could
            # cancel audio the device had already been handed. The coordinator
            # is now the single playback owner: one active player, seq order.
            played = False
            queued = False
            if want_play and fpath:
                with _TURN_LOCK:
                    if stale_speech_locked():
                        if not want_file:
                            Path(fpath).unlink(missing_ok=True)
                        self._json(200, {"status": "cancelled", "voice": voice,
                                         "played": False, "queued": False})
                        return
                    if _turn is not None:
                        # A named single sentence is sequence zero; keep
                        # the name so targeted cancellation can find it.
                        queued = _COORD.submit(_turn, _seq if _seq is not None else 0,
                                               fpath, temporary=not want_file)
                        played = queued
                    else:
                        # No turn context (CLI tts-say, backchannel/ack speaks with
                        # turn_id=null): give each segment its OWN turn. Sharing a
                        # fixed _UNORDERED turn advanced its "next" past seq 0
                        # after the first play, so every later segment was dropped
                        # as out_of_order -- synthesis "succeeded", nothing played
                        # (2026-10-18 silent-playback bug).
                        queued = _COORD.submit(f"{_UNORDERED}-{time.time_ns()}", 0, fpath, temporary=not want_file)
                        played = queued
            _STATE["last_playback"] = {"queued": queued, "turn_id": _turn,
                                       "seq": _seq, "file": fpath}
            self._json(200, {
                "status": "ok", "engine": "gsv_lite", "voice": voice,
                "text": text, "synth_time_s": dt,
                "prepared_hit": prepared_hit,
                "sample_rate": sr, "samples": len(pcm) // 2,
                "played": played, "queued": queued, "file": fpath if want_file else None,
                "behavior": {**meta,"voice":voice,"delivery":delivery,"speed":kw["speed"]},
            })
            return

        self._json(404, {"error": "not found", "path": p})


def _require_lite_env() -> None:
    """Fail loudly and usefully when started with the wrong interpreter.

    Deliberately does NOT re-exec: the venv is pinned in the systemd unit
    (runtime/gsv-lite-tts.service), which is how moonlight-tts.service worked
    too. Spawning a second interpreter from inside the server would make the
    unit lie about which python is actually serving.
    """
    try:
        import gsv_tts  # noqa: F401
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(
            "[lite-tts] FATAL: gsv_tts is not importable with this "
            f"interpreter ({sys.executable}): {e}\n"
            "[lite-tts] Run with the Lite venv instead:\n"
            "[lite-tts]   /opt/starlight-venvs/gsv-tts-lite-env/bin/python "
            "-u engines/tts/lite_server.py\n"
            "[lite-tts] or: systemctl --user start gsv-lite-tts\n")
        raise SystemExit(2) from e


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from engines.voice.persona_preference import preferred_persona

    if LITE_CHECKOUT and (Path(LITE_CHECKOUT) / "gsv_tts").is_dir():
        sys.path.insert(0, LITE_CHECKOUT)
    _require_lite_env()

    from http.server import ThreadingHTTPServer

    logger.info("gsv-lite tts starting on %s:%s (models=%s dtype=%s)",
                HOST, PORT, MODELS_DIR, _STATE["dtype"])
    class LocalHTTPServer(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            exc = sys.exc_info()[1]
            if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
                logger.debug("HTTP client disconnected: %s", type(exc).__name__)
                return
            super().handle_error(request, client_address)

    srv = LocalHTTPServer((HOST, PORT), Handler)
    srv.daemon_threads = True

    # BOOT WARMUP (migration 2026-10-18). Measured cold first call was
    # 267 s on this box (model load + CUDA graph capture), so a lazily
    # loaded engine advertises "idle" and then hangs a user's first
    # request for minutes. Warm the model and run the canary at startup so
    # /health only reports ready:true once inference genuinely works, and
    # the port is never advertised before that. The warmup audio is
    # discarded, never played to a user. Failure leaves the service
    # unready with the error recorded rather than crash-looping.
    def _warm() -> None:
        t0 = time.time()
        try:
            res = ensure_loaded(preferred_persona(valid=PERSONAS) or DEFAULT_VOICE)
            logger.info("boot warmup: model+canary ready in %.1fs (%s)",
                        time.time() - t0, res)
        except Exception as e:                       # noqa: BLE001
            _STATE.update(ready=False, error=f"warmup failed: {e}")
            logger.error("boot warmup FAILED after %.1fs: %s", time.time() - t0, e)

    threading.Thread(target=_warm, name="boot-warmup", daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        logger.info("shutting down")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
