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
import threading
import tempfile
import traceback
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse

# ── Performance: TF32 matmul + cuDNN autotune (applied before voice engines import torch) ──
import torch as _torch
_torch.backends.cudnn.benchmark = True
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
    if voice_name == "qiqi":
        return os.path.join(MOONLIGHT_DIR, "qiqi_tts")
    if voice_name in ("mi", "zero_two"):  # Zero Two uses same engine as Mi (Hu Tao voice)
        return os.path.join(MOONLIGHT_DIR, "mi_tts")
    return None


# Max concurrently-loaded voices before auto-evict (6GB card: ~2 voices + ASR fp16)
MAX_LOADED_VOICES = 2  # FP16 (1.4+1.9GB) + ASR fp16 (1.9GB) ≈ 5.2GB / 5.5GB budget ✅
VOICE_LRU = []  # access order; front = oldest

# Barge-in support (spec §15): set by POST /stop to halt playback mid-sentence.
STOP_PLAYBACK = threading.Event()


def _note_voice_used(voice_name: str):
    if voice_name in VOICE_LRU:
        VOICE_LRU.remove(voice_name)
    VOICE_LRU.append(voice_name)


def _ensure_headroom(voice_name: str):
    """Evict least-recently-used loaded voices when a new voice must load.
    On 6GB: ASR fp8 (~0.76GB) + one TTS voice (fp32-load ~3.8GB / fp16 ~2.6GB) is the safe max."""
    if voice_name in VOICES:
        return
    target_free_mb = 2200  # VRAM needed to load one FP16 v2ProPlus voice (~1.9GB peak)
    try:
        import torch
        free_mb = torch.cuda.mem_get_info()[0] / (1024 * 1024) if torch.cuda.is_available() else 99999
    except Exception:
        free_mb = 99999
    while len(VOICES) >= MAX_LOADED_VOICES or free_mb < target_free_mb:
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


def _engine_for(voice_name: str):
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
        _note_voice_used(voice_name)
    return VOICES.get(voice_name), None


def _generate_audio(engine, text: str, streaming: bool = False):
    sr, audio = engine._run_inference(text, streaming_mode=streaming)
    return sr, audio


def _audio_to_wav_bytes(sr, audio) -> bytes:
    import io
    import numpy as np
    from scipy.io import wavfile
    buf = io.BytesIO()
    if audio.dtype != np.int16:
        audio = (audio * 32767).astype(np.int16)
    wavfile.write(buf, sr, audio)
    return buf.getvalue()


def _play_audio(sr, audio):
    try:
        import numpy as np
        import sounddevice as sd
        if STOP_PLAYBACK.is_set():
            return False
        if audio.dtype != np.float32:
            audio = audio.astype(np.float32)
            if audio.max() > 1.0:
                audio = audio / 32767.0
        sd.play(audio, sr, blocking=False)
        time.sleep(0.1)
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
                "voices_loaded": list(VOICES.keys()),
                "vram_mb": vram_mb,
                "port": PORT,
            })
        elif path == "/config":
            self._send_json(200, {
                "streaming_mode": CONFIG.get("streaming_mode", True),
                "is_half": CONFIG.get("is_half", True),
                "voices_loaded": list(VOICES.keys()),
            })
        elif path == "/voices":
            info = {}
            for v in ("qiqi", "mi", "zero_two"):
                vdir = os.path.join(MOONLIGHT_DIR, f"{v}_tts")
                if v == "zero_two":
                    vdir = os.path.join(MOONLIGHT_DIR, "mi_tts")
                cfg_path = os.path.join(vdir, "config.yaml")
                info[v] = {
                    "loaded": v in VOICES,
                    "config": cfg_path,
                    "ref_audio": os.path.join(vdir, "ref_audio", "ref.wav"),
                    "weights": os.listdir(os.path.join(vdir, "weights")) if os.path.isdir(os.path.join(vdir, "weights")) else [],
                }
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
                                  "loaded": list(VOICES.keys())})
        elif path == "/admin/abort":
            # Barge-in: stop current playback immediately (spec §15).
            STOP_PLAYBACK.set()
            try:
                import sounddevice as sd
                sd.stop()
            except Exception:
                pass
            self._send_json(200, {"status": "ok", "aborted": True})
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
                                  "loaded": list(VOICES.keys())})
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
        elif path == "/config":
            # Set global defaults at runtime: {"streaming_mode": true|false, "is_half": true|false}
            if "streaming_mode" in payload:
                CONFIG["streaming_mode"] = _as_bool(payload.get("streaming_mode"), CONFIG.get("streaming_mode", True))
            if "is_half" in payload:
                CONFIG["is_half"] = _as_bool(payload.get("is_half"), CONFIG.get("is_half", True))
            print(f"[Moonlight] /config -> streaming_mode={CONFIG['streaming_mode']} is_half={CONFIG['is_half']}", flush=True)
            self._send_json(200, {"status": "ok", "streaming_mode": CONFIG["streaming_mode"], "is_half": CONFIG["is_half"]})
        elif path == "/stop":
            # Barge-in (spec §15): halt current TTS playback immediately.
            STOP_PLAYBACK.set()
            try:
                import sounddevice as sd
                sd.stop()
            except Exception:
                pass
            self._send_json(200, {"status": "ok", "stopped": True})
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
            # Dual-persona hot-swap (POST variant): unload ALL voices,
            # empty_cache, load the requested voice. One server, N voices.
            voice = (payload.get("voice_id") or payload.get("voice") or "qiqi").lower()
            if voice not in ("qiqi", "mi", "zero_two"):
                self._send_json(400, {"status": "error",
                                      "error": f"unknown voice {voice}; "
                                               f"supported: qiqi, mi, zero_two"})
                return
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
                except Exception as e:
                    print(f"[Moonlight] switch_voice unload {v} failed: {e}", flush=True)
            import gc
            gc.collect()
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                torch.cuda.synchronize()
            engine, err = _engine_for(voice)
            if err:
                self._send_json(500, {"status": "error", "error": err})
                return
            CONFIG["admin_state"] = "ready"
            STOP_PLAYBACK.clear()
            self._send_json(200, {"status": "ok", "voice": voice,
                                  "loaded": list(VOICES.keys())})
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

        if not text:
            self._send_json(400, {"error": "text required"})
            return
        if voice not in ("qiqi", "mi", "zero_two"):
            self._send_json(400, {"error": f"voice must be qiqi, mi, or zero_two, got {voice}"})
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
        # Evict other voices ONLY if we'd exceed MAX_LOADED_VOICES or VRAM budget.
        # FP16 allows both qiqi+mi resident (~1.5GB each). _ensure_headroom already
        # handles the LRU eviction via _engine_for, so only evict here if the
        # explicit VRAM check fails.
        if voice not in VOICES:
            import torch as _torch2
            try:
                free_mb = _torch2.cuda.mem_get_info()[0] / (1024 * 1024) if _torch2.cuda.is_available() else 99999
            except Exception:
                free_mb = 99999
            if len(VOICES) >= MAX_LOADED_VOICES or free_mb < 2200:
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
                            print(f"[Moonlight] Unloaded '{other}' to load '{voice}' (free {free_mb:.0f}MB, loaded={len(VOICES)})", flush=True)
                        except Exception:
                            pass

        # streaming_mode: request override > global /config default
        stream_mode = _as_bool(payload.get("streaming_mode"), CONFIG.get("streaming_mode", False)) if stream_on is None else stream_on
        try:
            t0 = time.time()
            sr, audio = _generate_audio(engine, text, streaming=stream_mode)
            t1 = time.time()
            played = False
            if play:
                played = _play_audio(sr, audio)
            resp = {
                "status": "ok",
                "voice": voice,
                "synth_time_s": round(t1 - t0, 2),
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
        # Evict other voices ONLY if we'd exceed MAX_LOADED_VOICES or VRAM budget.
        # FP16 allows both qiqi+mi resident. _ensure_headroom handles LRU eviction.
        if voice not in VOICES:
            import torch as _torch3
            try:
                free_mb = _torch3.cuda.mem_get_info()[0] / (1024 * 1024) if _torch3.cuda.is_available() else 99999
            except Exception:
                free_mb = 99999
            if len(VOICES) >= MAX_LOADED_VOICES or free_mb < 2200:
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
            sr, audio = _generate_audio(engine, text, streaming=stream_mode)
            wav_bytes = _audio_to_wav_bytes(sr, audio)
            self._send_bytes(200, "audio/wav", wav_bytes)
        except Exception as e:
            self._send_json(500, {"error": f"{type(e).__name__}: {e}"})

    def _handle_preload(self, payload: dict):
        voice = payload.get("voice", "qiqi").lower()
        if voice not in ("qiqi", "mi", "zero_two"):
            self._send_json(400, {"error": "voice must be qiqi, mi, or zero_two"})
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
            sr, audio = _generate_audio(engine, text, streaming=False)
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


def run_server(port=PORT):
    server = HTTPServer(("0.0.0.0", port), MoonlightHandler)
    print(f"[Moonlight] Server listening on http://0.0.0.0:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    run_server()