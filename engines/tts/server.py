#!/usr/bin/env python3
"""
🌙 Moonlight TTS HTTP API Server v4.2
Triple-voice (Qiqi + Mi + Zero Two) TTS server on port 9880.
Hot models in VRAM, streaming + speaker playback + file output + telegram send.

Endpoints:
  GET  /health         -> {"status":"ok","voices":{...},"vram_mb":N}
  GET  /voices         -> {"qiqi":{...},"mi":{...},"zero_two":{...}}
  POST /say            -> {"text":"...","voice":"qiqi|mi|zero_two","play":true,"file":false}
                         plays through speakers; optionally returns audio file
  POST /synthesize     -> {"text":"...","voice":"qiqi"} -> returns WAV file bytes
  POST /telegram        -> {"text":"...","voice":"qiqi","chat_id":"..."} -> sends audio to telegram (optional)
  POST /preload        -> {"voice":"qiqi"} -> warm load that voice into VRAM
  POST /unload         -> {"voice":"qiqi"} -> free VRAM for that voice
"""
import os
import sys
import json
import time
import queue as _queue
import threading
import tempfile
import traceback
import hashlib
import nlp_tts
from http.server import HTTPServer, BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

# ── Performance: TF32 matmul + cuDNN autotune (applied before voice engines import torch) ──
import torch as _torch
# cudnn.benchmark=False for REAL-TIME VOICE: benchmark=True re-tunes conv algorithms
# on every new VITS input shape (GPT output length varies per call), causing ~3s
# latency spikes. Deterministic heuristic selection is consistent (no re-tune).
_torch.backends.cudnn.benchmark = False
_torch.backends.cuda.matmul.allow_tf32 = True
_torch.backends.cudnn.allow_tf32 = True

# CRITICAL: strip Hermes PYTHONPATH leak before any TTS imports
os.environ.pop("PYTHONPATH", None)
os.environ["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"
os.environ["CUDA_VISIBLE_DEVICES"] = "0"

MOONLIGHT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, MOONLIGHT_DIR)

# Port for the Moonlight TTS API
PORT = 9880

# Voice registry: each voice is an independent engine instance
VOICES = {}
VOICE_LOCKS = {}

# Global request defaults — changeable at runtime via POST /config
#   streaming_mode: "on" (chunked, fast TTFB) | "off" (full-pass, higher-quality for long text)
CONFIG = {
    "streaming_mode": True,
    "is_half": True,
    "admin_state": "ready",   # Phase 3: remote juggler state ("ready"|"sleeping")
}


def _as_bool(v, default=False):
    if v is None:
        return default
    return str(v).lower() in ("on", "true", "1", "yes")


def _voice_dir(voice_name: str):
    # Registry-driven (voices.yaml): the zero_two persona borrows the Hu Tao (mi)
    # GPT-SoVITS engine — placeholder until a dedicated Zero Two ckpt is trained.
    # GPT-SoVITS carries exactly two trained voices: qiqi + mi.
    if voice_name == "qiqi":
        return os.path.join(MOONLIGHT_DIR, "qiqi_tts")
    if voice_name in ("mi", "zero_two"):
        return os.path.join(MOONLIGHT_DIR, "mi_tts")
    return None


# Max concurrently-loaded voices before auto-evict (6GB card: ~2 voices + ASR fp16)
MAX_LOADED_VOICES = 2  # FP16 (1.4+1.9GB) + ASR fp16 (1.9GB) ≈ 5.2GB / 5.5GB budget ✅
VOICE_LRU = []  # access order; front = oldest

# Barge-in support (spec §15): set by POST /stop to halt playback mid-sentence.
STOP_PLAYBACK = threading.Event()

# Real playback-end tracking (2026-08-16): sd.play(blocking=False) returns
# instantly after queueing, so the pipeline needs a way to know when audio
# actually stops — otherwise the mic re-opens while she's still speaking and
# she hears herself. PLAYING_UNTIL = epoch time when the last queued audio ends.
PLAYING_UNTIL = 0.0
PLAYING_LOCK = threading.Lock()

# Turn gating (2026-08-16): fixes "repeats last 2-3 words of previous reply".
# Each voice turn gets a monotonically-increasing id. /begin_turn flushes the
# sounddevice buffer and bumps the id; /say carries the caller's turn id and is
# DISCARDED if it no longer matches (stale threads from a barged-in turn can no
# longer queue tail audio into the next reply).
TURN_ID = 0
TURN_LOCK = threading.Lock()

# Keep-warm coordination: count of in-flight syntheses. Keep-warm pauses while >0
# so it never competes with real TTS work for SMs.
SYNTH_BUSY = 0
SYNTH_BUSY_LOCK = threading.Lock()
# GPU inference is NOT thread-safe: two concurrent _run_inference calls on the
# same (or even different) GPT-SoVITS models share one CUDA context and can
# corrupt each other's tensors. The server is threaded (parallel /say from the
# voice loop's sentence threads), so serialize all GPU synthesis here.
GPU_SYNTH_LOCK = threading.Lock()


def _free_engine(eng):
    """Drop model refs + reclaim VRAM. OOM-safe: if empty_cache itself
    throws (rare, fragmented driver) we keep going — process survives."""
    try:
        if hasattr(eng, "free_models"):
            eng.free_models()
    except Exception as e:
        print(f"[Moonlight] free_models failed: {e}", flush=True)
    try:
        import gc, torch
        gc.collect()
        torch.cuda.empty_cache()
    except Exception as e:
        print(f"[Moonlight] empty_cache failed: {e}", flush=True)


def _seed_for(text: str, voice: str) -> int:
    """Deterministic per (text, voice): same line + voice -> same take.
    Fixes 'different audio sometimes' — user hears stability, retries on
    request still vary (seed -1 from params overrides in _generate_audio)."""
    h = hashlib.sha256(f"{voice}|{text}".encode()).digest()
    return int.from_bytes(h[:4], "big") % 2_147_483_647


def _note_voice_used(voice_name: str):
    if voice_name in VOICE_LRU:
        VOICE_LRU.remove(voice_name)
    VOICE_LRU.append(voice_name)


def _ensure_headroom(voice_name: str):
    """Evict least-recently-used loaded voices when a new voice must load.
    On 6GB: ASR fp8 (~0.76GB) + one TTS voice (fp32-load ~3.8GB / fp16 ~2.6GB) is the safe max.
    Count DISTINCT ENGINES, not VOICES keys: zero_two borrows mi's engine, so the dict can
    hold 3 names over 2 engines — counting keys evicted a resident voice with plenty of VRAM
    free, and the next persona switch paid a full ~30s reload."""
    if voice_name in VOICES:
        return
    target_free_mb = 1500  # ~1.4GB voice load + slop; GPU-ASR off (was 2200)
    try:
        import torch
        free_mb = torch.cuda.mem_get_info()[0] / (1024 * 1024) if torch.cuda.is_available() else 99999
    except Exception:
        free_mb = 99999
    while len({id(e) for e in VOICES.values()}) >= MAX_LOADED_VOICES or free_mb < target_free_mb:
        victim = next((v for v in VOICE_LRU if v in VOICES and v != voice_name), None)
        if victim is None:
            victim = next((v for v in VOICES if v != voice_name), None)
        if victim is None:
            break
        try:
            eng = VOICES.pop(victim)
            VOICE_LOCKS.pop(victim, None)
            if victim in VOICE_LRU:
                VOICE_LRU.remove(victim)
            # Shared engine (zero_two borrows mi): dropping the engine drops aliases.
            for alias in [a for a, e in VOICES.items() if e is eng]:
                VOICES.pop(alias, None)
                VOICE_LOCKS.pop(alias, None)
                if alias in VOICE_LRU:
                    VOICE_LRU.remove(alias)
            del eng
            import gc, torch
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                free_mb = torch.cuda.mem_get_info()[0] / (1024 * 1024)
            print(f"[Moonlight] Auto-evicted '{victim}' to free VRAM for '{voice_name}' (free {free_mb:.0f}MB)", flush=True)
        except Exception as e:
            print(f"[Moonlight] Evict '{victim}' failed: {e}", flush=True)
            break


def _read_yaml(path: str):
    """Tiny YAML reader for our flat config files (key: value)."""
    cfg = {}
    with open(path) as f:
        for line in f:
            line = line.split("#", 1)[0].rstrip()
            if ":" in line:
                k, v = line.split(":", 1)
                cfg[k.strip()] = v.strip()
    return cfg


def _write_yaml(path: str, cfg: dict):
    """Write a flat key: value YAML preserving order from existing file."""
    order = []
    try:
        with open(path) as f:
            for line in f:
                line = line.split("#", 1)[0].rstrip()
                if ":" in line:
                    k = line.split(":", 1)[0].strip()
                    if k and k not in order:
                        order.append(k)
    except FileNotFoundError:
        pass
    for k in cfg:
        if k not in order:
            order.append(k)
    with open(path, "w") as f:
        for k in order:
            v = cfg[k]
            f.write(f"{k}: {v}\n")


def _engine_config_matches(voice_name: str, streaming_mode: bool, is_half: bool):
    voice_dir = _voice_dir(voice_name)
    if not voice_dir:
        return False
    cfg = _read_yaml(os.path.join(voice_dir, "config.yaml"))
    cur_stream = str(cfg.get("streaming_mode", "")).lower() in ("true", "on", "1")
    cur_half = str(cfg.get("is_half", "")).lower() in ("true", "1")
    return cur_stream == bool(streaming_mode) and cur_half == bool(is_half)


def _hot_reload_voice(voice_name: str, streaming_mode: bool, is_half: bool):
    voice_dir = _voice_dir(voice_name)
    if not voice_dir:
        return None, f"Unknown voice: {voice_name}"
    cfg_path = os.path.join(voice_dir, "config.yaml")
    cfg = _read_yaml(cfg_path)
    cfg["streaming_mode"] = "true" if streaming_mode else "false"
    cfg["is_half"] = "true" if is_half else "false"
    try:
        import guardian as _g
        if not _g.PROTECTED_REL:
            raise RuntimeError("guardian module not initialized")
        resp, code = _g.update_file(
            os.path.relpath(cfg_path, MOONLIGHT_DIR),
            _write_yaml_to_str(cfg_path, cfg),
            _g.PASSWORD,
        )
        if code != 200:
            return None, f"guardian rejected config write: {resp}"
        print(f"[Moonlight] Config saved via guardian hash={resp.get('hash')}", flush=True)
    except Exception as e:
        try:
            with open(cfg_path, "w") as f:
                _write_yaml_stream(f, cfg)
        except PermissionError:
            return None, f"Permission denied writing {cfg_path}: {e}"
        print(f"[Moonlight] Config saved directly (no guardian): {e}", flush=True)
    if voice_name in VOICES:
        try:
            eng = VOICES.pop(voice_name)
            if hasattr(eng, "free_models"):
                eng.free_models()
            import torch
            torch.cuda.empty_cache()
            print(f"[Moonlight] Unloaded '{voice_name}' for hot-reload", flush=True)
        except Exception as e:
            print(f"[Moonlight] Warning: unload during hot-reload failed: {e}", flush=True)
    return _engine_for(voice_name)


def _write_yaml_to_str(path: str, cfg: dict) -> str:
    import io
    buf = io.StringIO()
    _write_yaml_stream(buf, cfg)
    return buf.getvalue()


def _write_yaml_stream(f, cfg: dict):
    order = []
    try:
        with open(f.name if hasattr(f, 'name') else '') as orig:
            for line in orig:
                line = line.split("#", 1)[0].rstrip()
                if ":" in line:
                    k = line.split(":", 1)[0].strip()
                    if k and k not in order:
                        order.append(k)
    except Exception:
        pass
    for k in cfg:
        if k not in order:
            order.append(k)
    for k in order:
        if k in cfg:
            f.write(f"{k}: {cfg[k]}\n")


def _voice_alive(engine) -> bool:
    """True if the engine's pipeline + core models are present (not freed/corrupted).

    A 'zombie' engine stays registered in VOICES but its internal model is
    None (e.g. after a CUDA OOM mid-synth or a partial free) — /health would
    claim it's loaded while every /say 500s. Detect it so we can auto-reload.
    """
    try:
        p = getattr(engine, "_pipeline", None)
        if p is None:
            return False
        for attr in ("t2s_model", "vits_model"):
            if getattr(p, attr, None) is None:
                return False
        return True
    except Exception:
        return False


def _loaded_voices() -> list:
    """Honest voices_loaded: only voices whose engine is actually alive."""
    return [v for v, e in list(VOICES.items()) if _voice_alive(e)]


def _drop_voice(voice_name: str):
    """Remove a voice from the registry and free its VRAM (best-effort)."""
    eng = VOICES.pop(voice_name, None)
    VOICE_LOCKS.pop(voice_name, None)
    if voice_name in VOICE_LRU:
        VOICE_LRU.remove(voice_name)
    if eng is not None:
        try:
            if hasattr(eng, "free_models"):
                eng.free_models()
        except Exception:
            pass
        del eng
    import gc
    gc.collect()
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def _engine_for(voice_name: str, _reload_depth: int = 0):
    # MI PERSONA GUARD (2026-08-31): the "mi" PERSONA is Pocket-only (anna voice).
    # The Hu Tao ckpt loaded here as engine name "mi" belongs to the zero_two
    # persona. Direct /say or /synthesize with voice="mi" must never speak Hu Tao.
    if voice_name == "mi":
        return None, ("voice 'mi' is Pocket-only — use the :9881 persona adapter "
                      "(mi speaks 'anna'); for Zero Two's GPU voice use voice='zero_two'")
    # zero_two borrows the mi (Hu Tao) engine — reuse the loaded instance instead
    # of instantiating a duplicate (2-trained-voice VRAM budget).
    if voice_name == "zero_two" and "mi" in VOICES and _voice_alive(VOICES["mi"]):
        VOICES["zero_two"] = VOICES["mi"]
        _note_voice_used("mi")  # LRU tracks the shared engine's real identity
        return VOICES["zero_two"], None
    if voice_name not in VOICES:
        _ensure_headroom(voice_name)
        voice_dir = _voice_dir(voice_name)
        if not voice_dir:
            return None, f"Unknown voice: {voice_name}. Supported: qiqi, mi, zero_two"
        try:
            src_dir = os.path.join(voice_dir, "src")
            src_gpt_dir = os.path.join(src_dir, "GPT_SoVITS")
            src_eres_dir = os.path.join(src_gpt_dir, "eres2net")
            for p in (src_dir, src_gpt_dir, src_eres_dir):
                if p not in sys.path:
                    sys.path.insert(0, p)
            import importlib.util
            mod_name = f"moonlight_voice_{voice_name}"
            if mod_name in sys.modules:
                del sys.modules[mod_name]
            spec = importlib.util.spec_from_file_location(
                mod_name, os.path.join(voice_dir, "tts_engine.py")
            )
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)
            QiqiTTS = getattr(mod, "QiqiTTS", None)
            if QiqiTTS is None:
                return None, f"Voice '{voice_name}' missing QiqiTTS class"
            engine = QiqiTTS(config_path=os.path.join(voice_dir, "config.yaml"))
            VOICES[voice_name] = engine
            VOICE_LOCKS[voice_name] = threading.Lock()
            _note_voice_used(voice_name)
            print(f"[Moonlight] Loaded voice '{voice_name}'", flush=True)
            # ── P2+P3: Pre-cache ref audio + kernel warmup ──
            try:
                ref_audio = os.path.join(voice_dir, "ref_audio", "ref.wav")
                if os.path.exists(ref_audio):
                    # Access the underlying GPT-SoVITS pipeline to cache ref audio
                    if hasattr(engine, "_pipeline") and engine._pipeline is not None:
                        engine._pipeline.set_ref_audio(ref_audio)
                        print(f"[Moonlight] Ref audio cached for '{voice_name}'", flush=True)
                    # Warmup: run a dummy synthesis to compile CUDA kernels + cuDNN
                    t_warm = time.time()
                    sr, audio = engine._run_inference("test", streaming_mode=False)
                    del audio
                    import torch as _t
                    if _t.cuda.is_available():
                        _t.cuda.synchronize()
                    print(f"[Moonlight] Warmup synth for '{voice_name}' done in {time.time()-t_warm:.1f}s", flush=True)
            except Exception as e:
                print(f"[Moonlight] Warmup for '{voice_name}' failed (non-fatal): {e}", flush=True)
        except Exception as e:
            import traceback
            return None, f"Failed to load {voice_name}: {e}\n{traceback.format_exc()}"
    else:
        # Zombie-engine self-heal: if the registered engine's model is None
        # (CUDA OOM / partial free), drop it and reload ONCE so /say works
        # again instead of 500-ing forever.
        if not _voice_alive(VOICES[voice_name]):
            if _reload_depth >= 1:
                return None, f"Voice '{voice_name}' failed to reload (model is None)"
            print(f"[Moonlight] Zombie engine detected for '{voice_name}' — dropping + reloading", flush=True)
            _drop_voice(voice_name)
            return _engine_for(voice_name, _reload_depth=_reload_depth + 1)
        _note_voice_used(voice_name)
    return VOICES.get(voice_name), None


def _generate_audio(engine, text: str, streaming: bool = False, emotion: str = None, voice: str = None, seed: int = None):
    # Pass explicit inference params matching the spec:
    # speed=1.15, top_k=5, sample_steps=12, cut0, streaming=False
    # emotion: route to the voice's emotion ref clip (web-ui model + library).
    # seed: deterministic take (see _seed_for); None -> engine default.
    global SYNTH_BUSY
    text = nlp_tts.normalize(text)
    kw = {}
    if emotion and voice:
        try:
            import emotion_router
            r = emotion_router.ref_for(voice, emotion)
            if r:
                kw = dict(ref_audio_path=r["path"], prompt_text=r["text"], prompt_lang="en")
        except Exception as e:
            print(f"[Moonlight][EMO] router failed: {e}", flush=True)
    if seed is not None:
        kw["seed"] = seed   # AFTER emotion kw or it gets clobbered
    speed = 1.15
    if emotion:
        try:
            import emotion_router
            speed = emotion_router.speed_for(emotion)
        except Exception:
            pass
    with SYNTH_BUSY_LOCK:
        SYNTH_BUSY += 1
    try:
        params = dict(streaming_mode=streaming, speed_factor=speed, top_k=5,
                      sample_steps=12, text_split_method="cut0", **kw)
        for attempt in range(2):
            try:
                # Serialize GPU inference across the threaded server (see GPU_SYNTH_LOCK).
                with GPU_SYNTH_LOCK:
                    sr, audio = engine._run_inference(text, **params)
                return sr, audio
            except Exception as e:
                es = str(e).lower()
                if attempt or "out of memory" not in es and "cublas" not in es and "cudnn" not in es:
                    raise
                # OOM / one-shot cuDNN-cublas hiccup: free VRAM, retry once
                # at half sample_steps (shorter graph -> less memory). Keeps
                # the service up instead of 500-ing the turn.
                print(f"[Moonlight] inference error ({e}) — clearing VRAM, retrying once", flush=True)
                _free_engine(engine)
                VOICES.pop(voice, None)
                engine.reload_models()
                params["sample_steps"] = 8
                params["seed"] = -1
    finally:
        with SYNTH_BUSY_LOCK:
            SYNTH_BUSY -= 1


def _audio_to_wav_bytes(sr, audio) -> bytes:
    import io
    import numpy as np
    from scipy.io import wavfile
    buf = io.BytesIO()
    if audio.dtype != np.int16:
        audio = (audio * 32767).astype(np.int16)
    wavfile.write(buf, sr, audio)
    return buf.getvalue()


# ── Synthesis cache (2026-08-16, latency) ────────────────────────────────
# Fixed replies (intent acks, fast replies, wake acks) are re-synthesized from
# scratch every time (~0.6-1.4s of GPT-SoVITS inference). Caching the audio for
# short, repeated texts makes those replies play INSTANTLY (cache hit skips the
# model entirely). Only short texts are cached — long LLM replies are unique.
SYNTH_CACHE_DIR = os.path.join(MOONLIGHT_DIR, "synth_cache")
SYNTH_CACHE_MAX_CHARS = 120   # only cache short fixed strings
SYNTH_CACHE_MAX_FILES = 400   # LRU cap
os.makedirs(SYNTH_CACHE_DIR, exist_ok=True)


# VOICE ENABLE/DISABLE (2026-09-11): qiqi + hu_tao(zero_two) can each be turned
# off at runtime; state persists to voice_state.json so restarts keep it.
VOICE_STATE_PATH = os.path.join(MOONLIGHT_DIR, "voice_state.json")

def _load_voice_state():
    try:
        with open(VOICE_STATE_PATH) as f:
            d = json.load(f)
        return {"qiqi": bool(d.get("qiqi", True)), "zero_two": bool(d.get("zero_two", True))}
    except Exception:
        return {"qiqi": True, "zero_two": True}

def _save_voice_state():
    with open(VOICE_STATE_PATH, "w") as f:
        json.dump(VOICE_STATE, f)

VOICE_STATE = _load_voice_state()

def _voice_enabled(voice_name: str) -> bool:
    return VOICE_STATE.get(voice_name, True)


def _cache_key(text: str, voice: str, emotion=None) -> str:
    import hashlib
    norm = " ".join(text.lower().split())
    # NOTE: deliberately NOT keyed by streaming_mode — the same cached audio is
    # valid for both modes (short fixed replies), and voice_loop's tts_speak()
    # sends streaming_mode=False while the global default is True; keying by
    # mode would split the cache and make live calls miss the prewarmed entries.
    return hashlib.sha1(f"{voice}|{emotion or ''}|{norm}".encode()).hexdigest()[:20]


# Dynamic content that must NEVER be cached (would replay stale values).
import re as _re
_NO_CACHE_RE = _re.compile(
    r"\d{1,2}:\d{2}|\b\d{1,2}\s*(am|pm)\b|\b(january|february|march|april|may|june|july|"
    r"august|september|october|november|december)\s+\d{1,2}\b|\b(monday|tuesday|wednesday|"
    r"thursday|friday|saturday|sunday)\b",
    _re.IGNORECASE,
)


def _cacheable(text: str) -> bool:
    return len(text) <= SYNTH_CACHE_MAX_CHARS and not _NO_CACHE_RE.search(text)


def _resolve_emotion(payload, text, voice):
    """Explicit emotion > auto-detect (if enabled) > None (default ref)."""
    em = (payload.get("emotion") or "").strip().lower() or None
    if em == "none":
        return None
    if em == "auto" or em is None:
        if CONFIG.get("auto_emotion", True):
            try:
                import emotion_router
                em = emotion_router.detect(text)[0]
            except Exception:
                em = None
    return em


def _cache_get(text: str, voice: str, emotion=None):
    """Return (sr, audio) on cache hit, else None. Touches file for LRU."""
    if not _cacheable(text):
        return None
    path = os.path.join(SYNTH_CACHE_DIR, f"{_cache_key(text, voice, emotion)}.npz")
    if not os.path.isfile(path):
        return None
    try:
        import numpy as np
        with np.load(path) as d:
            sr = int(d["sr"])
            audio = d["audio"]
        os.utime(path)  # LRU touch
        return sr, audio
    except Exception:
        return None


def _cache_put(text: str, voice: str, sr: int, audio, emotion=None):
    """Store synthesized audio for a short text (best-effort, LRU-evicted)."""
    if not _cacheable(text):
        return
    try:
        import numpy as np
        path = os.path.join(SYNTH_CACHE_DIR, f"{_cache_key(text, voice, emotion)}.npz")
        np.savez_compressed(path, sr=np.int32(sr), audio=np.asarray(audio))
        # LRU eviction when over cap
        files = sorted(
            (os.path.join(SYNTH_CACHE_DIR, f) for f in os.listdir(SYNTH_CACHE_DIR)
             if f.endswith(".npz")),
            key=lambda p: os.path.getmtime(p),
        )
        while len(files) > SYNTH_CACHE_MAX_FILES:
            os.remove(files.pop(0))
    except Exception as e:
        print(f"[Moonlight] synth cache put failed: {e}", flush=True)


# ── Sequential playback queue (2026-08-16, fixes TTS speech cutting) ──────────
# BUG: the voice loop synthesizes sentences in PARALLEL threads and each calls
# sd.play(blocking=False). sounddevice's play() REPLACES the active output
# buffer — it does NOT queue. So when sentence N+1 finished synthesizing while
# sentence N was still playing, it stomped the buffer and cut sentence N
# mid-word. Fix: a single playback worker drains a FIFO queue and plays each
# chunk with blocking=True, so chunks can never overlap. Synthesis stays
# parallel (fast); only playback is serialized.
#
# ORDERING: because synthesis is parallel, a cache-hit sentence can finish (and
# try to play) BEFORE an earlier sentence. Each /say carries a `seq` (sentence
# index within its turn); a reorder buffer holds out-of-order chunks and only
# releases them to the play queue in seq order. A gap-timeout skips a seq that
# never arrives (its synth failed) so later sentences aren't stuck forever.
PLAY_QUEUE = _queue.Queue()
REORDER_LOCK = threading.Lock()
# turn_id -> {"next": int, "pending": {seq: (sr, audio)}, "wait_since": float}
REORDER = {}
REORDER_GAP_TIMEOUT = 4.0  # s — skip a missing seq after this long.
# Must exceed the slowest realistic per-sentence synth (typically 0.5–1s once the
# voice is loaded) so a slow-but-successful sentence is never mistaken for a
# failed one and dropped. Only a genuinely failed synth (whose /say never
# arrives) waits this long before playback moves past it.


def _drain_play_queue():
    """Drop all not-yet-played chunks + clear reorder state (barge-in/new turn)."""
    dropped = 0
    while True:
        try:
            PLAY_QUEUE.get_nowait()
            dropped += 1
        except _queue.Empty:
            break
    with REORDER_LOCK:
        REORDER.clear()
    return dropped


def _release_locked(state):
    """Flush consecutive in-order chunks from the reorder buffer to the queue.

    Caller holds REORDER_LOCK. Advances state["next"] and, if we've been waiting
    on a missing seq past the gap timeout, skips it so playback keeps moving.
    """
    while True:
        nxt = state["next"]
        if nxt in state["pending"]:
            sr, audio = state["pending"].pop(nxt)
            state["next"] += 1
            state["wait_since"] = time.time()
            PLAY_QUEUE.put((sr, audio, state["turn_id"]))
            continue
        # nxt not ready yet — maybe its synth failed and will never arrive.
        if state["pending"] and (time.time() - state["wait_since"]) > REORDER_GAP_TIMEOUT:
            # Skip the gap: advance past the missing seq.
            state["next"] += 1
            state["wait_since"] = time.time()
            continue
        break


def _playback_worker():
    """Single consumer: play queued chunks one at a time, in order.

    Also sweeps the reorder buffer while idle so a missing seq (a failed synth
    whose /say never arrives) can't stall later sentences forever — after
    REORDER_GAP_TIMEOUT the gap is skipped and playback moves on.

    The whole loop body is wrapped so an unexpected exception can NEVER kill
    the worker silently (that would mute every later sentence).
    """
    import numpy as np
    import sounddevice as sd
    while True:
        try:
            try:
                item = PLAY_QUEUE.get(timeout=0.5)
            except _queue.Empty:
                # Idle sweep: release chunks whose gap has timed out, prune old turns.
                now = time.time()
                with REORDER_LOCK:
                    for tid in list(REORDER.keys()):
                        state = REORDER[tid]
                        if state["pending"]:
                            if (now - state["wait_since"]) > REORDER_GAP_TIMEOUT:
                                _release_locked(state)
                        elif (now - state["wait_since"]) > 60:
                            # Finished turn, nothing pending — drop the state.
                            REORDER.pop(tid, None)
                continue
            try:
                sr, audio, turn_id = item
            except Exception:
                continue
            # Turn gate: a barge-in bumped TURN_ID after this chunk was queued —
            # discard it so a stale turn's tail can't leak into the next reply.
            if turn_id is not None:
                with TURN_LOCK:
                    current = TURN_ID
                if int(turn_id) != current:
                    print(f"[Moonlight][PLAY-DBG] worker DROP chunk turn={turn_id} != current={current}", flush=True)
                    continue
            if STOP_PLAYBACK.is_set():
                print(f"[Moonlight][PLAY-DBG] worker DROP chunk turn={turn_id} STOP_PLAYBACK set", flush=True)
                continue
            if audio.dtype != np.float32:
                audio = audio.astype(np.float32)
                if audio.max() > 1.0:
                    audio = audio / 32767.0
            # blocking=True: wait until this chunk fully finishes before the
            # next one starts — this is what prevents the cut.
            dur = len(audio) / float(sr)
            t_play = time.time()
            sd.play(audio, sr, blocking=True)
            # wall≈dur proves the chunk played to completion (no cut).
            print(f"[Moonlight][PLAY] chunk turn={turn_id} dur={dur:.2f}s wall={time.time()-t_play:.2f}s qleft={PLAY_QUEUE.qsize()}", flush=True)
        except Exception as e:
            # Never let the worker die — log and keep consuming the queue.
            import traceback
            print(f"[Moonlight] Playback worker error (continuing): {e}\n{traceback.format_exc()}", flush=True)


def _play_audio(sr, audio, turn_id=None, seq=None):
    """Enqueue audio for sequential, in-order playback (non-blocking).

    Returns True once accepted. Actual playback happens in the worker thread.
    seq (sentence index within the turn) drives the reorder buffer so parallel
    synthesis can't play sentences out of order. seq=None plays immediately
    (backward compat for callers that don't track ordering).
    """
    try:
        if STOP_PLAYBACK.is_set():
            print(f"[Moonlight][PLAY-DBG] _play_audio REJECT turn={turn_id} seq={seq} STOP_PLAYBACK set", flush=True)
            return False
        # Predictive playback-end tracking: extend PLAYING_UNTIL by this chunk's
        # duration so /playing stays true until the whole queued reply finishes
        # (the voice loop gates the mic on this — prevents her hearing herself).
        global PLAYING_UNTIL
        with PLAYING_LOCK:
            base = max(PLAYING_UNTIL, time.time())
            PLAYING_UNTIL = base + len(audio) / float(sr) + 0.15  # +150ms safety

        if seq is None or turn_id is None:
            PLAY_QUEUE.put((sr, audio, turn_id))
            return True

        with REORDER_LOCK:
            state = REORDER.get(turn_id)
            if state is None:
                state = {"turn_id": turn_id, "next": 0, "pending": {},
                         "wait_since": time.time()}
                REORDER[turn_id] = state
            if seq == state["next"]:
                PLAY_QUEUE.put((sr, audio, turn_id))
                state["next"] += 1
                state["wait_since"] = time.time()
                _release_locked(state)  # flush any consecutive pending chunks
            elif seq > state["next"]:
                state["pending"][seq] = (sr, audio)
                _release_locked(state)  # may skip a timed-out gap
            else:
                print(f"[Moonlight][PLAY-DBG] _play_audio DROP late/dup turn={turn_id} seq={seq} next={state['next']}", flush=True)
        return True
    except Exception as e:
        print(f"[Moonlight] Speaker playback failed: {e}", flush=True)
        return False


class MoonlightHandler(BaseHTTPRequestHandler):
    def _send_json(self, code: int, payload: dict):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, code: int, content_type: str, body: bytes):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        print(f"[Moonlight] {self.address_string()} {fmt % args}", flush=True)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            import subprocess
            vram_mb = 0
            try:
                out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=5)
                vram_mb = int(out.stdout.strip().split("\n")[0])
            except Exception:
                pass
            self._send_json(200, {
                "status": "ok",
                "voices_loaded": _loaded_voices(),
                "vram_mb": vram_mb,
                "port": PORT,
            })
        elif path == "/voice-state":
            self._send_json(200, {"status": "ok", "enabled": dict(VOICE_STATE)})
        elif path == "/playing":
            # Real playback state (2026-08-16): the voice pipeline polls this to
            # know when she has actually FINISHED speaking, so it can keep the
            # mic gated until then (prevents her hearing her own voice).
            with PLAYING_LOCK:
                remaining = PLAYING_UNTIL - time.time()
            self._send_json(200, {
                "playing": remaining > 0,
                "remaining_s": round(max(0.0, remaining), 3),
            })
        elif path == "/turn":
            # Current turn id (2026-08-16): streaming voice-loop threads poll
            # this after a barge-in to notice their turn was invalidated and
            # stop generating/sending further sentences immediately.
            with TURN_LOCK:
                current = TURN_ID
            self._send_json(200, {"turn_id": current})
        elif path == "/config":
            self._send_json(200, {
                "streaming_mode": CONFIG.get("streaming_mode", True),
                "is_half": CONFIG.get("is_half", True),
                "auto_emotion": CONFIG.get("auto_emotion", True),
                "voices_loaded": _loaded_voices(),
            })
        elif path == "/voices":
            info = {}
            for v in ("qiqi", "mi", "zero_two"):
                vdir = _voice_dir(v)  # registry-driven: zero_two borrows mi_tts
                cfg_path = os.path.join(vdir, "config.yaml")
                info[v] = {
                    "loaded": v in VOICES and _voice_alive(VOICES[v]),
                    "config": cfg_path,
                    "ref_audio": os.path.join(vdir, "ref_audio", "ref.wav"),
                    "weights": os.listdir(os.path.join(vdir, "weights")) if os.path.isdir(os.path.join(vdir, "weights")) else [],
                }
            # Workers: Pocket TTS staff (speak via :9881 adapter, not this GPU engine)
            try:
                import yaml as _yaml
                _reg = _yaml.safe_load(open(os.path.join(MOONLIGHT_DIR, "voices.yaml")))
                info["workers"] = {
                    k: {"pocket_voice": w.get("pocket_voice"),
                        "supervisor": w.get("supervisor"),
                        "role": w.get("role")}
                    for k, w in _reg.get("workers", {}).items()}
            except Exception as _e:
                info["workers"] = {"error": str(_e)}
            self._send_json(200, info)
        elif path == "/admin/state":
            self._send_json(200, {"status": "ok",
                                  "state": CONFIG.get("admin_state", "ready"),
                                  "voices_loaded": list(VOICES.keys())})
        elif path == "/admin/unload":
            # Remote Juggler (Phase 3): free ALL voice VRAM, go to "sleeping".
            CONFIG["admin_state"] = "sleeping"
            STOP_PLAYBACK.set()
            evicted = []
            for v in list(VOICES):
                try:
                    eng = VOICES.pop(v)
                    VOICE_LOCKS.pop(v, None)
                    if v in VOICE_LRU:
                        VOICE_LRU.remove(v)
                    if hasattr(eng, "free_models"):
                        try:
                            eng.free_models()
                        except Exception:
                            pass
                    evicted.append(v)
                except Exception as e:
                    print(f"[Moonlight] admin/unload {v} failed: {e}", flush=True)
            import gc
            gc.collect()
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                torch.cuda.synchronize()
            self._send_json(200, {"status": "ok", "state": "sleeping", "evicted": evicted})
        elif path == "/admin/load":
            # Remote Juggler (Phase 3): warm-load the default voice back to VRAM.
            CONFIG["admin_state"] = "ready"
            STOP_PLAYBACK.clear()
            engine, err = _engine_for("qiqi")
            if err:
                self._send_json(500, {"status": "error", "state": "ready", "error": err})
                return
            self._send_json(200, {"status": "ok", "state": "ready", "voice": "qiqi",
                                  "loaded": _loaded_voices()})
        elif path == "/admin/abort":
            # Barge-in: stop current playback immediately (spec §15).
            STOP_PLAYBACK.set()
            _drain_play_queue()  # drop queued-but-unplayed chunks
            try:
                import sounddevice as sd
                sd.stop()
            except Exception:
                pass
            self._send_json(200, {"status": "ok", "aborted": True})
        elif path == "/admin/vram":
            # HOLO-DECK H1: VRAM audit endpoint. Per-process + torch-allocated
            # breakdown, is_half proof, LRU order (for the hub's watchdog).
            import subprocess
            gpu_used = gpu_total = gpu_free = 0
            tts_pid_mb = 0
            try:
                out = subprocess.run(
                    ["nvidia-smi", "--query-gpu=memory.used,memory.total,memory.free",
                     "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=5)
                gpu_used, gpu_total, gpu_free = [int(x) for x in out.stdout.strip().split(",")]
                out2 = subprocess.run(
                    ["nvidia-smi", "--query-compute-apps=pid,used_memory",
                     "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=5)
                for line in out2.stdout.strip().splitlines():
                    parts = [x.strip() for x in line.split(",")]
                    if len(parts) == 2 and parts[0] == str(os.getpid()):
                        tts_pid_mb = int(parts[1])
            except Exception:
                pass
            torch_alloc = 0
            try:
                import torch
                if torch.cuda.is_available():
                    torch_alloc = int(torch.cuda.memory_allocated() / (1024 * 1024))
            except Exception:
                pass
            self._send_json(200, {
                "status": "ok",
                "is_half": CONFIG.get("is_half", True),
                "voices_loaded": _loaded_voices(),
                "voice_lru": list(VOICE_LRU),
                "tts_process_mb": tts_pid_mb,
                "torch_allocated_mb": torch_alloc,
                "gpu_used_mb": gpu_used,
                "gpu_total_mb": gpu_total,
                "gpu_free_mb": gpu_free,
            })
        elif path == "/admin/evict_lru":
            # HOLO-DECK H1 watchdog hook: unload the LEAST-recently-used voice
            # to free VRAM. Never evicts the active (most-recent) voice and
            # never drops below one resident voice. Returns the evicted voice.
            qs = urlparse(self.path).query
            keep = None
            if qs:
                import urllib.parse as _up
                k = _up.parse_qs(qs).get("keep")
                if k:
                    keep = k[0].lower()
            candidates = [v for v in VOICE_LRU if v in VOICES and v != keep]
            if not candidates:
                candidates = [v for v in VOICES if v != keep]
            if len(candidates) <= 0 or len(VOICES) <= 1:
                self._send_json(200, {"status": "ok", "evicted": None,
                                      "reason": "only one voice resident",
                                      "loaded": _loaded_voices()})
                return
            victim = candidates[0]  # front of LRU = least recently used
            try:
                eng = VOICES.pop(victim)
                VOICE_LOCKS.pop(victim, None)
                if victim in VOICE_LRU:
                    VOICE_LRU.remove(victim)
                if hasattr(eng, "free_models"):
                    try:
                        eng.free_models()
                    except Exception:
                        pass
                del eng
                import gc
                gc.collect()
                import torch
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                print(f"[Moonlight] WATCHDOG evicted '{victim}' (keep={keep}) to free VRAM", flush=True)
                self._send_json(200, {"status": "ok", "evicted": victim,
                                      "loaded": _loaded_voices()})
            except Exception as e:
                self._send_json(500, {"status": "error", "error": str(e)})
        elif path == "/admin/switch_voice":
            # GET variant for the RemoteEngineAdapter (uses GET everywhere).
            voice = "qiqi"
            qs = urlparse(self.path).query
            if qs:
                import urllib.parse as _up
                v = _up.parse_qs(qs).get("voice_id") or _up.parse_qs(qs).get("voice")
                if v:
                    voice = v[0].lower()
            engine, err = _engine_for(voice)
            if err:
                self._send_json(500, {"status": "error", "error": err})
                return
            self._send_json(200, {"status": "ok", "voice": voice,
                                  "loaded": _loaded_voices()})
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            self._send_json(400, {"error": "invalid JSON"})
            return

        if path == "/say":
            self._handle_say(payload)
        elif path == "/synthesize":
            self._handle_synthesize(payload)
        elif path == "/preload":
            self._handle_preload(payload)
        elif path == "/unload":
            self._handle_unload(payload)
        elif path in ("/voice/enable", "/voice/disable"):
            want_on = path.endswith("enable")
            vs = payload.get("voice", "both")
            names = {"qiqi": ["qiqi"], "hu_tao": ["zero_two"], "zero_two": ["zero_two"],
                     "both": ["qiqi", "zero_two"]}.get(vs, [vs])
            bad = [n for n in names if n not in VOICE_STATE]
            if bad:
                self._send_json(400, {"error": f"unknown voice(s): {bad}"})
                return
            for n in names:
                VOICE_STATE[n] = want_on
                if not want_on:
                    # free the VRAM immediately (lazy reload on re-enable).
                    # zero_two shares its engine object with the "mi" key —
                    # drop every alias that points at the same engine.
                    eng = VOICES.pop(n, None)
                    VOICE_LOCKS.pop(n, None)
                    if n in VOICE_LRU:
                        VOICE_LRU.remove(n)
                    if eng is not None:
                        for alias in [a for a, e2 in VOICES.items() if e2 is eng]:
                            VOICES.pop(alias, None)
                            VOICE_LOCKS.pop(alias, None)
                            if alias in VOICE_LRU:
                                VOICE_LRU.remove(alias)
                    if eng and hasattr(eng, "free_models"):
                        try:
                            eng.free_models()
                        except Exception:
                            pass
            if not want_on:
                try:
                    import torch
                    torch.cuda.empty_cache()
                except Exception:
                    pass
            _save_voice_state()
            print(f"[Moonlight] voice {'ON' if want_on else 'OFF'}: {names} -> {VOICE_STATE}", flush=True)
            self._send_json(200, {"status": "ok", "enabled": dict(VOICE_STATE)})
        elif path == "/config":
            # Set global defaults at runtime: {"streaming_mode": true|false, "is_half": true|false}
            if "streaming_mode" in payload:
                CONFIG["streaming_mode"] = _as_bool(payload.get("streaming_mode"), CONFIG.get("streaming_mode", True))
            if "is_half" in payload:
                CONFIG["is_half"] = _as_bool(payload.get("is_half"), CONFIG.get("is_half", True))
            if "auto_emotion" in payload:
                CONFIG["auto_emotion"] = _as_bool(payload.get("auto_emotion"), CONFIG.get("auto_emotion", True))
            print(f"[Moonlight] /config -> streaming_mode={CONFIG['streaming_mode']} is_half={CONFIG['is_half']} auto_emotion={CONFIG.get('auto_emotion', True)}", flush=True)
            self._send_json(200, {"status": "ok", "streaming_mode": CONFIG["streaming_mode"], "is_half": CONFIG["is_half"], "auto_emotion": CONFIG.get("auto_emotion", True)})
        elif path == "/stop":
            # Barge-in (spec §15): halt current TTS playback immediately.
            STOP_PLAYBACK.set()
            global PLAYING_UNTIL, TURN_ID
            _drain_play_queue()  # drop queued-but-unplayed chunks first
            with PLAYING_LOCK:
                PLAYING_UNTIL = 0.0  # audio halted → nothing playing anymore
            # Invalidate the current turn (2026-08-16): the interrupted turn's
            # streaming threads may still be mid-synthesis with leftover sentences
            # (e.g. a trailing "Hahaha!"). Bumping TURN_ID makes their in-flight
            # /say calls hit the stale-turn gate and get DISCARDED, so tail audio
            # can't leak into whatever the user says next. This is the fix for the
            # "she laughs right after I cut her off" bug.
            with TURN_LOCK:
                TURN_ID += 1
            try:
                import sounddevice as sd
                sd.stop()
            except Exception:
                pass
            self._send_json(200, {"status": "ok", "stopped": True})
        elif path == "/begin_turn":
            # Turn gating: flush any queued audio from a previous turn and bump
            # the turn id. Stale /say calls (old turn id) are then discarded,
            # so a barged-in turn's tail words can't leak into the next reply.
            # (TURN_ID global already declared in the /stop branch above.)
            _drain_play_queue()  # drop queued-but-unplayed chunks from old turn
            try:
                import sounddevice as sd
                sd.stop()  # flush the output buffer
            except Exception:
                pass
            with PLAYING_LOCK:
                PLAYING_UNTIL = 0.0  # flushed → previous audio no longer playing
            STOP_PLAYBACK.clear()
            with TURN_LOCK:
                TURN_ID += 1
                new_id = TURN_ID
            self._send_json(200, {"status": "ok", "turn_id": new_id})
        elif path == "/evict":
            # Resource manager (spec §16): unload ALL voices, free VRAM.
            evicted = []
            for v in list(VOICES):
                try:
                    eng = VOICES.pop(v)
                    VOICE_LOCKS.pop(v, None)
                    if v in VOICE_LRU:
                        VOICE_LRU.remove(v)
                    if hasattr(eng, "free_models"):
                        try:
                            eng.free_models()
                        except Exception:
                            pass
                    evicted.append(v)
                except Exception as e:
                    print(f"[Moonlight] evict {v} failed: {e}", flush=True)
            import gc
            gc.collect()
            import torch
            torch.cuda.empty_cache()
            self._send_json(200, {"status": "ok", "evicted": evicted})
        elif path == "/resume":
            # Clear the stop flag so a fresh /say can play again.
            STOP_PLAYBACK.clear()
            self._send_json(200, {"status": "ok", "resumed": True})
        elif path == "/admin/switch_voice":
            # Dual-persona hot-swap (POST variant).
            # T3: NON-EVICTING — both qiqi+mi stay resident. Switching is just
            # selecting the already-loaded engine (dict lookup, <50ms). We no
            # longer unload-all-then-reload; _engine_for returns instantly for a
            # resident voice and only loads on demand for a missing one.
            voice = (payload.get("voice_id") or payload.get("voice") or "qiqi").lower()
            if voice not in ("qiqi", "zero_two"):  # mi persona = Pocket-only (anna)
                self._send_json(400, {"status": "error",
                                      "error": f"unknown voice {voice}; "
                                               f"supported: qiqi, mi, zero_two"})
                return
            engine, err = _engine_for(voice)
            if err:
                self._send_json(500, {"status": "error", "error": err})
                return
            # Mark this voice most-recently-used (never evicted while resident)
            _note_voice_used(voice)
            CONFIG["admin_state"] = "ready"
            STOP_PLAYBACK.clear()
            self._send_json(200, {"status": "ok", "voice": voice,
                                  "loaded": _loaded_voices()})
        elif path == "/telegram":
            self._handle_telegram(payload)
        elif path == "/admin/update":
            self._handle_admin_update(payload, self.headers)
        else:
            self._send_json(404, {"error": "unknown endpoint"})

    def _handle_say(self, payload: dict):
        text = (payload.get("text") or "").strip()
        voice = payload.get("voice", "qiqi").lower()
        play = payload.get("play", True)
        return_file = payload.get("file", False)
        streaming_mode = payload.get("streaming_mode")
        is_half = payload.get("is_half")
        req_seed = payload.get("seed")
        seed = _seed_for(text, voice) if req_seed in (None, "") else int(req_seed)

        # Turn gating: discard audio from a stale (barged-in) turn so its tail
        # words can't leak into the next reply. Callers without a turn_id are
        # unaffected (backward compatible).
        caller_turn = payload.get("turn_id")
        # Sentence index within the turn — drives the reorder buffer so parallel
        # synthesis plays in order. None → play immediately (no ordering).
        caller_seq = payload.get("seq")
        if caller_seq is not None:
            try:
                caller_seq = int(caller_seq)
            except Exception:
                caller_seq = None
        if caller_turn is not None:
            with TURN_LOCK:
                current = TURN_ID
            if int(caller_turn) != current:
                self._send_json(200, {"status": "discarded", "reason": "stale_turn",
                                      "turn_id": caller_turn, "current_turn": current})
                return

        if not text:
            self._send_json(400, {"error": "text required"})
            return
        if voice not in ("qiqi", "zero_two"):  # mi persona = Pocket-only (anna)
            self._send_json(400, {"error": f"voice must be qiqi, mi, or zero_two, got {voice}"})
            return
        if not _voice_enabled(voice):
            self._send_json(200, {"status": "disabled", "voice": voice})
            return

        stream_on = None
        if streaming_mode is not None:
            stream_on = str(streaming_mode).lower() in ("on", "true", "1", "yes")
        half_on = None
        if is_half is not None:
            half_on = str(is_half).lower() in ("true", "1", "yes", "on")

        engine, err = _engine_for(voice)
        if err:
            self._send_json(500, {"error": err})
            return

        try:
            import subprocess
            out = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5)
            free_vram = int(out.stdout.strip().split("\n")[0])
        except Exception:
            free_vram = 9999

        other_voice = "mi" if voice == "qiqi" else "qiqi"
        # T3: both qiqi+mi are resident (FP16, ~4.4GB total with ASR). Evict
        # ONLY when the slot count is exceeded — never on a free-VRAM heuristic,
        # which wrongly evicted a resident voice whenever another process
        # (e.g. MiniCPM5 fallback) temporarily used VRAM.
        if voice not in VOICES:
            if len(VOICES) >= MAX_LOADED_VOICES:
                for other in list(VOICES):
                    if other != voice:
                        try:
                            eng = VOICES.pop(other)
                            VOICE_LOCKS.pop(other, None)
                            if other in VOICE_LRU:
                                VOICE_LRU.remove(other)
                            if hasattr(eng, "free_models"):
                                eng.free_models()
                            import torch
                            torch.cuda.empty_cache()
                            print(f"[Moonlight] Unloaded '{other}' to load '{voice}' (slots full, loaded={len(VOICES)})", flush=True)
                        except Exception:
                            pass

        # streaming_mode: request override > global /config default
        stream_mode = _as_bool(payload.get("streaming_mode"), CONFIG.get("streaming_mode", False)) if stream_on is None else stream_on
        try:
            t0 = time.time()
            emotion = _resolve_emotion(payload, text, voice)
            cached = _cache_get(text, voice, emotion)
            if cached is not None:
                sr, audio = cached
                cache_hit = True
            else:
                sr, audio = _generate_audio(engine, text, streaming=stream_mode, emotion=emotion, voice=voice, seed=seed)
                cache_hit = False
                _cache_put(text, voice, sr, audio, emotion)
            t1 = time.time()
            played = False
            if play:
                # turn_id tags the chunk so the playback worker can discard it
                # if a barge-in bumps the turn before it reaches the speakers.
                # seq (sentence index) drives the reorder buffer so parallel
                # synthesis plays sentences in the right order.
                played = _play_audio(sr, audio, turn_id=caller_turn, seq=caller_seq)
            resp = {
                "status": "ok",
                "voice": voice,
                "emotion": emotion,
                "synth_time_s": round(t1 - t0, 2),
                "cache_hit": cache_hit,
                "sample_rate": sr,
                "played": played,
                "samples": len(audio),
            }
            if return_file:
                wav_bytes = _audio_to_wav_bytes(sr, audio)
                out_path = os.path.join(MOONLIGHT_DIR, "output", f"speech_{int(time.time()*1000)}.wav")
                with open(out_path, "wb") as f:
                    f.write(wav_bytes)
                resp["file"] = out_path
            self._send_json(200, resp)
        except Exception as e:
            import traceback
            self._send_json(500, {"error": f"{type(e).__name__}: {e}\n{traceback.format_exc()}"})

    def _handle_synthesize(self, payload: dict):
        text = (payload.get("text") or "").strip()
        voice = payload.get("voice", "qiqi").lower()
        if not text:
            self._send_json(400, {"error": "text required"})
            return
        if not _voice_enabled(voice):
            self._send_json(200, {"status": "disabled", "voice": voice})
            return
        # Evict other voices ONLY if we'd exceed MAX_LOADED_VOICES or VRAM budget.
        # FP16 allows both qiqi+mi resident. _ensure_headroom handles LRU eviction.
        if voice not in VOICES:
            import torch as _torch3
            try:
                free_mb = _torch3.cuda.mem_get_info()[0] / (1024 * 1024) if _torch3.cuda.is_available() else 99999
            except Exception:
                free_mb = 99999
            if len(VOICES) >= MAX_LOADED_VOICES or free_mb < 1500:
                for other in list(VOICES):
                    if other != voice:
                        try:
                            eng = VOICES.pop(other)
                            VOICE_LOCKS.pop(other, None)
                            if other in VOICE_LRU:
                                VOICE_LRU.remove(other)
                            if hasattr(eng, "free_models"):
                                eng.free_models()
                            import torch
                            torch.cuda.empty_cache()
                            print(f"[Moonlight] Unloaded '{other}' to load '{voice}' on /synthesize (free {free_mb:.0f}MB)", flush=True)
                        except Exception:
                            pass
        engine, err = _engine_for(voice)
        if err:
            self._send_json(500, {"error": err})
            return
        # streaming_mode: request override > global /config default
        stream_mode = _as_bool(payload.get("streaming_mode"), CONFIG.get("streaming_mode", True))
        try:
            emotion = _resolve_emotion(payload, text, voice)
            sr, audio = _generate_audio(engine, text, streaming=stream_mode, emotion=emotion, voice=voice,
                                        seed=_seed_for(text, voice))
            wav_bytes = _audio_to_wav_bytes(sr, audio)
            self._send_bytes(200, "audio/wav", wav_bytes)
        except Exception as e:
            self._send_json(500, {"error": f"{type(e).__name__}: {e}"})

    def _handle_preload(self, payload: dict):
        voice = payload.get("voice", "qiqi").lower()
        if voice not in ("qiqi", "zero_two"):  # mi persona = Pocket-only (anna)
            self._send_json(400, {"error": "voice must be qiqi, mi, or zero_two"})
            return
        # VRAM GATE FIX (2026-09-13): /preload ignored voice_state.json, so the
        # per-wake predictive preload re-loaded a voice the user switched OFF
        # ("turned off qiqi and hu tao but GPU still loaded"). Off = off; the
        # persona-switch path enables explicitly before preloading.
        if not _voice_enabled(voice):
            self._send_json(200, {"status": "skipped", "reason": "disabled",
                                  "voice": voice})
            return
        # Let _ensure_headroom (via _engine_for) handle eviction based on
        # MAX_LOADED_VOICES + VRAM budget. FP16 means both qiqi+mi fit.
        engine, err = _engine_for(voice)
        if err:
            self._send_json(500, {"error": err})
            return
        self._send_json(200, {"status": "loaded", "voice": voice})

    def _handle_unload(self, payload: dict):
        voice = payload.get("voice", "").lower()
        if voice in VOICES:
            try:
                eng = VOICES[voice]
                if hasattr(eng, "free_models"):
                    try:
                        eng.free_models()
                    except Exception:
                        pass
                # Drop every reference so the engine + its CUDA tensors can be GC'd
                del VOICES[voice]
                VOICE_LOCKS.pop(voice, None)
                if voice in VOICE_LRU:
                    VOICE_LRU.remove(voice)
                # Shared engine (zero_two borrows mi): purging one name purges aliases
                # pointing at the same object, so no zombie references survive.
                for alias in [a for a, e in VOICES.items() if e is eng]:
                    del VOICES[alias]
                    VOICE_LOCKS.pop(alias, None)
                    if alias in VOICE_LRU:
                        VOICE_LRU.remove(alias)
                eng = None
                import gc
                gc.collect()
                import torch
                torch.cuda.empty_cache()
                self._send_json(200, {"status": "unloaded", "voice": voice})
            except Exception as e:
                self._send_json(500, {"error": str(e)})
        else:
            self._send_json(200, {"status": "not loaded", "voice": voice})

    def _handle_telegram(self, payload: dict):
        text = (payload.get("text") or "").strip()
        voice = payload.get("voice", "qiqi").lower()
        if not text:
            self._send_json(400, {"error": "text required"})
            return
        engine, err = _engine_for(voice)
        if err:
            self._send_json(500, {"error": err})
            return
        try:
            emotion = _resolve_emotion(payload, text, voice)
            sr, audio = _generate_audio(engine, text, streaming=False, emotion=emotion, voice=voice)
            wav_bytes = _audio_to_wav_bytes(sr, audio)
            out_path = os.path.join(MOONLIGHT_DIR, "output", f"tg_{voice}_{int(time.time()*1000)}.wav")
            with open(out_path, "wb") as f:
                f.write(wav_bytes)
            self._send_json(200, {
                "status": "ok",
                "voice": voice,
                "file": out_path,
                "note": "Audio saved. Use Hermes send_message with MEDIA: to deliver to Telegram.",
            })
        except Exception as e:
            self._send_json(500, {"error": f"{type(e).__name__}: {e}"})

    def _handle_admin_update(self, payload: dict, headers):
        import guardian as _g
        auth = headers.get("Authorization", "")
        password = None
        if auth.startswith("Bearer "):
            password = auth[7:].strip()
        if password != _g.PASSWORD:
            self._send_json(403, {"error": "forbidden: invalid password"})
            return
        path_rel = payload.get("path")
        content = payload.get("content")
        if not path_rel or content is None:
            self._send_json(400, {"error": "path and content required"})
            return
        resp, code = _g.update_file(path_rel, content, password)
        if code == 200:
            self._send_json(200, resp)
        else:
            self._send_json(code, resp)


def _keep_warm_loop():
    """Keep GPU clocks boosted between TTS calls.

    Laptop RTX 3050 has persistence_mode=Disabled (needs sudo), so the GPU
    drops to 210MHz idle between calls and takes ~1-2s to ramp back to
    1965MHz. That ramp is the bimodal VITS-decode latency (0.05s vs 3.0s).
    A periodic CUDA matmul with a real duty cycle keeps the SMs active so
    clocks stay boosted. ~25% duty (0.1s work / 0.4s cycle) holds ~1800MHz
    while leaving 75% of the GPU free for actual synthesis.
    """
    try:
        import torch
        if not torch.cuda.is_available():
            return
        dev = torch.device("cuda")
        # Modest persistent tensors — enough work to hold clocks, tiny VRAM
        a = torch.randn(1024, 1024, device=dev, dtype=torch.float16)
        b = torch.randn(1024, 1024, device=dev, dtype=torch.float16)
        print("[Moonlight] Keep-warm thread started (GPU clock hold, 25% duty, idle-aware)", flush=True)
        while True:
            # Pause while a real synthesis is running — never compete for SMs
            with SYNTH_BUSY_LOCK:
                busy = SYNTH_BUSY > 0
            if busy:
                time.sleep(0.2)
                continue
            try:
                t_end = time.time() + 0.10  # 100ms of work
                while time.time() < t_end:
                    _ = a @ b
                torch.cuda.synchronize()
            except Exception:
                pass
            time.sleep(0.30)  # 300ms rest -> ~25% duty cycle
    except Exception as e:
        print(f"[Moonlight] Keep-warm failed to start: {e}", flush=True)


def _startup_preload():
    """Preload BOTH GPU voices (qiqi + mi) at boot with one warmup synth each.

    T3 spec: both voices resident, never unloaded between turns.
    FP16 budget: qiqi ~1.4GB + mi ~1.3GB + ASR ~1.5GB ≈ 4.2GB < 5GB.
    Warmup synth compiles CUDA kernels + cuDNN heuristics so the first real
    turn is fast (no cold-load penalty). Runs in a background thread so the
    HTTP server comes up immediately.

    NOTE (2026-08-31): the 'mi' ENGINE here is the Hu Tao ckpt, which belongs
    to the zero_two persona. The "mi" PERSONA speaks Pocket/lola only — the
    name is kept for engine identity; zero_two reuses this loaded instance.
    """
    # Boot preload (2026-08-31): qiqi + zero_two (the Hu Tao ckpt's owner). The
    # engine loads under the zero_two name; /say "zero_two" reuses it instantly.
    # VRAM GATE FIX (2026-09-13): respect voice_state.json — a voice the user
    # switched OFF must stay OFF across restarts. Booting both every time was
    # the "turned off qiqi and hu tao but GPU still loaded" bug.
    for voice in ("qiqi", "zero_two"):
        if not VOICE_STATE.get(voice, True):
            print(f"[Moonlight] Startup preload '{voice}' SKIPPED (switched off)",
                  flush=True)
            continue
        try:
            t0 = time.time()
            engine, err = _engine_for(voice)
            if err:
                print(f"[Moonlight] Startup preload '{voice}' failed: {err}", flush=True)
                continue
            # One dummy warmup synth (compiles kernels, warms cuDNN heuristic cache)
            try:
                _generate_audio(engine, "Warmup.", streaming=False)
            except Exception as e:
                print(f"[Moonlight] Warmup synth '{voice}' failed (non-fatal): {e}", flush=True)
            print(f"[Moonlight] Startup preload '{voice}' ready in {time.time()-t0:.1f}s", flush=True)
        except Exception as e:
            print(f"[Moonlight] Startup preload '{voice}' error: {e}", flush=True)
    try:
        import torch
        if torch.cuda.is_available():
            used = torch.cuda.memory_allocated() / (1024*1024)
            print(f"[Moonlight] Both voices resident. Torch VRAM allocated: {used:.0f}MB", flush=True)
    except Exception:
        pass


def run_server(port=PORT):
    # Start keep-warm BEFORE loading voices so clocks are boosted during load too
    kw = threading.Thread(target=_keep_warm_loop, daemon=True, name="gpu-keep-warm")
    kw.start()
    # Sequential playback worker (fixes TTS speech cutting): one consumer plays
    # queued chunks in order with blocking=True so parallel /say can't overlap.
    pw = threading.Thread(target=_playback_worker, daemon=True, name="playback-worker")
    pw.start()
    # 2026-08-31: bind localhost only (was 0.0.0.0 — exposed TTS to the LAN)
    server = ThreadingHTTPServer(("127.0.0.1", port), MoonlightHandler)
    server.daemon_threads = True
    print(f"[Moonlight] Server listening on http://0.0.0.0:{port}", flush=True)
    # Preload both voices in background (server stays responsive during load)
    pl = threading.Thread(target=_startup_preload, daemon=True, name="startup-preload")
    pl.start()
    server.serve_forever()


if __name__ == "__main__":
    run_server()