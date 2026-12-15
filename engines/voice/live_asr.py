"""Live ASR streaming — ChatGPT/Gemini-style real-time transcription.

Instead of buffering the whole command and re-transcribing it AFTER silence
(~0.4s of dead time), this streams each mic chunk to the ASR WebSocket AS IT
ARRIVES. The server computes partials in parallel with the user's speech, so
when silence is detected the final transcript is ready near-instantly (the
server reuses the last partial's en-US hypothesis and only adds one hi-IN
pass).

Usage (from the pipeline audio loop):
    stream = LiveASRStream(on_partial=cb)
    stream.start()                 # when recording starts (wake / barge-in)
    stream.send_chunk(chunk)       # every mic chunk while recording
    text = stream.finish(timeout)  # on silence → returns final transcript
"""

import asyncio
import json
import logging
import os
import queue
import threading
import time
from urllib.parse import urlsplit

try:
    from .atomic_preferences import read_json, update_json
except ImportError:
    from atomic_preferences import read_json, update_json

import numpy as np

logger = logging.getLogger("moonlight.live_asr")

# NOTE (step A, 2026-10-17): port 8765 is NOT listening. This default is
# only a fallback; production resolves the endpoint through
# get_asr_config()["effective_ws"] = ws://127.0.0.1:8780/v1/asr/stream
# because the live backend is "service". Kept so the legacy branch still
# has a default, but do NOT test against it directly.
ASR_WS_URL = "ws://127.0.0.1:8765/ws"

# ── ASR endpoint registry (TUI-editable) ─────────────────────────
# Effective config precedence: saved explicit choices > runtime cache >
# environment > DEFAULTS. Setters commit durable storage before runtime. The default
# backend is the starlight-asr service (:8780); "legacy" is the old
# parakeet WS (:8765). Streams read the config at open time, so switches
# apply from the next turn without an engine restart.
STATE_FILE = os.path.expanduser("~/.local/state/starlight/asr_endpoints.json")

DEFAULTS = {
    "backend": "service",
    "service_http": "http://127.0.0.1:8780",
    "service_ws": "ws://127.0.0.1:8780/v1/asr/stream",
    "legacy_ws": "ws://127.0.0.1:8765/ws",
}
_ENV_KEYS = {
    "backend": "ASR_BACKEND",
    "service_http": "ASR_SERVICE_HTTP_URL",
    "service_ws": "ASR_SERVICE_WS_URL",
    "legacy_ws": "ASR_LEGACY_WS_URL",
}
_WS_KEYS = ("service_ws", "legacy_ws")
_runtime: dict = {}


def _read_state_file() -> dict:
    return read_json(STATE_FILE)


def _resolved(saved: dict) -> dict:
    """Resolve one coherent saved snapshot; explicit saved choices win."""
    result = {}
    for key in DEFAULTS:
        value = saved.get(key)
        if value is None:
            value = _runtime.get(key)
        if value is None:
            value = os.environ.get(_ENV_KEYS[key], "").strip() or DEFAULTS[key]
        result[key] = _validate(key, value)
    return result


def _effective(key: str) -> str:
    return _resolved(_read_state_file())[key]


def _validate(key: str, value: str) -> str:
    if type(value) is not str:
        raise ValueError(f"{key} must be a string")
    v = value.strip()
    if key == "backend":
        v = v.lower()
        if v not in ("service", "legacy"):
            raise ValueError("backend must be service|legacy")
        return v
    if not v or len(v) > 2048 or any(c.isspace() or ord(c) < 32 for c in v):
        raise ValueError(f"{key} must be a valid bounded URL")
    expected = ("ws", "wss") if key in _WS_KEYS else ("http", "https")
    try:
        parsed = urlsplit(v)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"{key} has an invalid URL authority") from exc
    if (parsed.scheme not in expected or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or port == 0):
        raise ValueError(f"{key} must be an endpoint URL without credentials, query or fragment")
    return v.rstrip("/")


def set_asr_config(backend=None, service_http=None, service_ws=None,
                   legacy_ws=None) -> dict:
    """Validate, durably save, then acknowledge the effective endpoint config."""
    incoming = {"backend": backend, "service_http": service_http,
                "service_ws": service_ws, "legacy_ws": legacy_ws}
    updates = {k: _validate(k, v) for k, v in incoming.items()
               if v is not None}
    if not updates:
        return get_asr_config()
    merged = update_json(STATE_FILE, lambda saved: {**_resolved(saved), **updates})
    _runtime.update(merged)
    logger.info("[LIVE_ASR] saved endpoint fields: %s", ", ".join(sorted(updates)))
    return _config(merged)


def _config(cfg: dict) -> dict:
    cfg = dict(cfg)
    cfg["effective_ws"] = (cfg["service_ws"] if cfg["backend"] == "service"
                           else cfg["legacy_ws"])
    cfg["effective_http"] = (cfg["service_http"]
                             if cfg["backend"] == "service" else None)
    return cfg


def get_asr_config() -> dict:
    """Effective routing derived from one coherent preference-file snapshot."""
    return _config(_resolved(_read_state_file()))


def normalize_asr_url(which: str, value: str) -> dict:
    """One operator-typed endpoint → the stored config field(s).

    which="service" accepts an HTTP base (ws target derived as
    <host>:<port>/v1/asr/stream) or a full ws:// URL (http derived).
    which="legacy" accepts a ws:// URL (or http:// host:port → /ws).
    Raises ValueError on anything else so the TUI can show a real error.
    """
    v = (value or "").strip().rstrip("/")
    if not v:
        raise ValueError("empty endpoint")
    if which == "service":
        if v.startswith(("ws://", "wss://")):
            rest = v.split("://", 1)[1]
            ws = v if "/" in rest else v + "/v1/asr/stream"
            host = rest.split("/", 1)[0]
            scheme = "https" if ws.startswith("wss") else "http"
            return {"service_ws": ws, "service_http": f"{scheme}://{host}"}
        if v.startswith(("http://", "https://")):
            host = v.split("://", 1)[1].split("/", 1)[0]
            scheme = "wss" if v.startswith("https") else "ws"
            return {"service_http": v,
                    "service_ws": f"{scheme}://{host}/v1/asr/stream"}
    if which == "legacy" and v.startswith(("ws://", "wss://")):
        rest = v.split("://", 1)[1]
        return {"legacy_ws": v if "/" in rest else v + "/ws"}
    if which == "legacy" and v.startswith(("http://", "https://")):
        host = v.split("://", 1)[1].split("/", 1)[0]
        scheme = "wss" if v.startswith("https") else "ws"
        return {"legacy_ws": f"{scheme}://{host}/ws"}
    raise ValueError(f"expects an http:// or ws:// endpoint, got {value!r}")


def make_live_asr_stream(on_partial=None, *, config=None):
    """Construct the chosen protocol; an explicit config is frozen for its start."""
    chosen = dict(get_asr_config() if config is None else config)
    if chosen["backend"] == "service":
        from service_asr import ServiceASRStream
        stream = ServiceASRStream(on_partial=on_partial)
    elif chosen["backend"] == "legacy":
        stream = LiveASRStream(on_partial=on_partial)
    else:
        raise ValueError("Unsupported ASR backend")
    if config is not None:
        stream._next_config = chosen
    return stream


def next_start(current_stream, on_partial=None, *, stop_timeout=0.25):
    """Return (stream, new_generation_started) at a capture-turn boundary.

    A live turn remains untouched. A closing worker must release its slot before
    a replacement can start. Endpoint and readiness targets freeze for the new
    generation; saved edits apply at the next boundary.
    """
    old = current_stream
    thread = getattr(old, "_thread", None) if old is not None else None
    if old is not None and old.active and thread is not None and thread.is_alive():
        return old, False
    chosen = dict(get_asr_config())
    backend = chosen["backend"]
    if backend not in ("service", "legacy"):
        raise ValueError("Unsupported ASR backend")
    callback = on_partial if on_partial is not None else getattr(old, "on_partial", None)
    if old is not None and not old.stop(timeout=stop_timeout):
        return old, False
    stream = old if old is not None and getattr(old, "backend", None) == backend else make_live_asr_stream(
        on_partial=callback, config=chosen)
    stream.on_partial = callback
    stream._next_config = chosen
    return stream, bool(stream.start())

# Sentinel objects for the send queue
_STOP = object()     # close the connection
_END = object()      # send {"type":"end"} and await final


class LiveASRStream:
    """Stream mic audio to the ASR server live; return the final transcript."""

    def __init__(self, on_partial=None):
        self.on_partial = on_partial          # callback(partial_text)
        self.backend = "legacy"
        self._next_config = None
        self._session_config = None
        self._send_q: "queue.Queue" = queue.Queue()
        self._thread = None
        self._lifecycle_lock = threading.RLock()
        self._generation = 0
        self._cancelled = False
        self._loop = None
        self.active = False
        self.last_partial = ""
        self._final = None
        self._final_ready = threading.Event()
        self._connected = threading.Event()
        self._connect_failed = threading.Event()
        # Live stats (2026-08-18): prove the stream is alive + measure it
        self.partial_count = 0
        self.started_t = None
        self.first_partial_t = None
        self.last_final = ""
        self.last_final_latency_s = None   # stream-open → final
        self.finish_latency_s = None       # silence(end) → final (the real ASR stage)

    # ── public API ────────────────────────────────────────────────
    def stop(self, timeout: float = 3.0) -> bool:
        """Request close and join the previous worker, including after cancel."""
        with self._lifecycle_lock:
            self.active = False
            generation = self._generation
            thread = self._thread
            self._send_q.put_nowait(_STOP)
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        alive = bool(thread is not None and thread.is_alive())
        with self._lifecycle_lock:
            if generation == self._generation:
                self._connected.clear()
        if alive:
            logger.warning("[LIVE_ASR] worker did not exit within %.1fs", timeout)
        return not alive

    def start(self):
        """Start without blocking capture; never overlap two queue generations."""
        with self._lifecycle_lock:
            old = self._thread
            if self.active and old is not None and old.is_alive():
                return True
            if old is not None and old.is_alive():
                old.join(timeout=0.25)
                if old.is_alive():
                    logger.warning("[LIVE_ASR] previous stream still closing; use batch fallback")
                    return False
            self._session_config = dict(self._next_config or get_asr_config())
            self._next_config = None
            self._generation += 1
            self._cancelled = False
            self.active = True
            self._final = None
            self._final_ready = threading.Event()
            self._connected.clear()
            self._connect_failed.clear()
            self.last_partial = ""
            self.last_final = ""
            self.partial_count = 0
            self.started_t = time.time()
            self.first_partial_t = None
            self.finish_latency_s = None
            self.last_final_latency_s = None
            while not self._send_q.empty():
                try:
                    self._send_q.get_nowait()
                except queue.Empty:
                    break
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
            return True

    def send_chunk(self, chunk: np.ndarray):
        """Queue one audio chunk (int16 @16kHz) for streaming."""
        with self._lifecycle_lock:
            if not self.active:
                return
            try:
                self._send_q.put_nowait(chunk.astype(np.int16).tobytes())
            except Exception:
                pass

    def finish(self, timeout: float = 8.0) -> str:
        """Return an authoritative final or let the caller retry its full buffer."""
        with self._lifecycle_lock:
            generation = self._generation
            if self._cancelled:
                return ""
            if not self.active:
                self.last_final = self._final if self._final is not None else ""
                return self.last_final
            t_finish = time.time()
            completed = self._final_ready
            self._send_q.put_nowait(_END)
        got = completed.wait(timeout=timeout)
        with self._lifecycle_lock:
            if generation != self._generation or self._cancelled:
                return ""  # an older finish must not stop or rewrite the new turn
            self.active = False
            self.finish_latency_s = round(time.time() - t_finish, 3)
            self._send_q.put_nowait(_STOP)
            if got and self._final is not None:
                if self.started_t is not None:
                    self.last_final_latency_s = round(time.time() - self.started_t, 3)
                self.last_final = self._final
                return self._final
            self.last_final = ""
            self._connect_failed.set()
            return ""

    def cancel(self):
        """Request cancellation without allowing its sentinel into a new turn."""
        with self._lifecycle_lock:
            self._cancelled = True
            self.active = False
            self._connected.clear()
            self._send_q.put_nowait(_STOP)
            self._final_ready.set()

    def stats(self) -> dict:
        """Live ASR stream state for the UI (2026-08-18)."""
        first_partial_ms = None
        if self.started_t and self.first_partial_t:
            first_partial_ms = round((self.first_partial_t - self.started_t) * 1000)
        return {
            "active": self.active,
            "connected": bool(self.active and self._connected.is_set()),
            "connection_failed": self._connect_failed.is_set(),
            "partial_count": self.partial_count,
            "last_partial": self.last_partial[:80],
            "last_final": self.last_final[:80],
            "first_partial_ms": first_partial_ms,
            "finish_latency_ms": (round(self.finish_latency_s * 1000)
                                  if self.finish_latency_s is not None else None),
            "stream_total_ms": (round(self.last_final_latency_s * 1000)
                                if self.last_final_latency_s is not None else None),
            "backend": "legacy",
            "active_stream_backend": self.backend if self.active else None,
            "endpoint": (self._session_config or get_asr_config())["legacy_ws"],
        }

    # ── background worker ─────────────────────────────────────────
    def _run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._stream())
        except Exception as e:
            logger.warning(f"[LIVE_ASR] worker error: {e}")
            self._connect_failed.set()
            self._final_ready.set()
        finally:
            try:
                self._loop.close()
            except Exception:
                pass
            self._connected.clear()
            self.active = False
            if self._final is None:
                self._connect_failed.set()
            self._final_ready.set()

    async def _stream(self):
        import websockets
        ws_url = (self._session_config or get_asr_config())["legacy_ws"]
        try:
            async with websockets.connect(
                ws_url, max_size=10_000_000, open_timeout=5, close_timeout=1
            ) as ws:
                if not self.active:
                    return
                self._connected.set()
                receiver = asyncio.create_task(self._recv_loop(ws))
                try:
                    while True:
                        if not self.active:
                            break
                        if receiver.done():
                            await receiver
                            break
                        try:
                            item = await asyncio.to_thread(self._send_q.get, True, 0.05)
                        except queue.Empty:
                            if not self.active:
                                break
                            continue
                        if item is _STOP or not self.active:
                            break
                        if item is _END:
                            await ws.send(json.dumps({"type": "end"}))
                        else:
                            await ws.send(item)
                finally:
                    if not receiver.done():
                        receiver.cancel()
                    await asyncio.gather(receiver, return_exceptions=True)
        except Exception as exc:
            logger.warning("[LIVE_ASR] connection failed (%s)", type(exc).__name__)
            self._connect_failed.set()
            self._final_ready.set()

    async def _recv_loop(self, ws):
        try:
            while True:
                msg = await ws.recv()
                if self._cancelled:
                    return
                try:
                    d = json.loads(msg)
                except Exception:
                    continue
                if "partial" in d and d["partial"]:
                    self.last_partial = d["partial"]
                    self.partial_count += 1
                    if self.first_partial_t is None:
                        self.first_partial_t = time.time()
                    if self.on_partial:
                        try:
                            self.on_partial(d["partial"])
                        except Exception:
                            pass
                elif "final" in d:
                    self._final = d.get("final", "")
                    self._final_ready.set()
                    return
        except asyncio.CancelledError:
            raise
        except Exception:
            self._connect_failed.set()
            self._final_ready.set()
