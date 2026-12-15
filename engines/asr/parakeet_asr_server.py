#!/usr/bin/env python3
"""
Starlight Parakeet-Unified ASR Server — GPU FP16, true streaming
================================================================
Drop-in replacement for starlight_asr_server.py (Nemotron 3.5).

SAME CONTRACT (voice loop / Pi / viewers unchanged):
- WS  ws://127.0.0.1:8765/ws     → PCM16 LE chunks → {"partial": "..."} / {"final": "..."}
- HTTP http://127.0.0.1:8766/health, /admin/state, /admin/load, /admin/unload, /admin/abort

Model: nvidia/parakeet-unified-en-0.6b (.nemo) — 5.91% WER, joint offline+streaming
transducer. GPU FP16 (Ampere 3050 6GB) with CPU fallback via HF_HUB_OFFLINE.

Run: /run/media/starlight/Data Storage/MOONLIGHT V2/.venv/bin/python3 -u parakeet_asr_server.py
"""
import asyncio, json, os, sys, tempfile, threading, time, warnings, logging
import faulthandler, signal as _sig
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
faulthandler.register(_sig.SIGUSR1, all_threads=True)  # kill -USR1 <pid> → stack dump
import numpy as np
import soundfile as sf
import websockets

warnings.filterwarnings("ignore")
os.environ["NEMO_LOG_LEVEL"] = "ERROR"
os.environ["HYDRA_FULL_ERROR"] = "0"
os.environ["NEMO_ONELOGGER_DISABLE"] = "1"
os.environ["TOKENIZERS_PARALLELISM"] = "false"
os.environ["TMPDIR"] = "/home/starlight/tmp"
os.makedirs("/home/starlight/tmp", exist_ok=True)

sys.path.insert(0, "/run/media/starlight/Data Storage/MOONLIGHT V2/.venv/lib/python3.11/site-packages")

for name in ["nemo", "pytorch_lightning", "lhotse", "omegaconf", "hydra"]:
    logging.getLogger(name).setLevel(logging.ERROR)

MODEL_PATH = "/opt/starlight-venvs/models/parakeet-unified-en-0.6b/parakeet-unified-en-0.6b.nemo"
SAMPLE_RATE = 16000
# STREAMING (2026-09-05): Tier A sliding-window partials + full-buffer final.
# See engines/asr/RESEARCH_streaming.md + streaming.py. Off = legacy path.
STREAMING_ENABLED = os.environ.get("ASR_STREAMING", "on") != "off"

ADMIN_STATE = "loaded"
BOOT_TIME = time.time()
MODEL = None
MODEL_LOCK = threading.Lock()
ABORT_EVENT = threading.Event()
# Listener socket fds — exported for watchdog liveness probes (a live ASR
# holds these open; the 6c61cc0 commit referenced this set before defining it,
# which would have NameError-crashed main() on the next restart).
_LISTEN_FDS: set[int] = set()
HTTP_PORT = 8766
WS_PORT = 8765


def load_model():
    """Load Parakeet Unified 0.6B onto GPU FP16 (fallback CPU FP32)."""
    global MODEL, ADMIN_STATE
    with MODEL_LOCK:
        if MODEL is not None:
            return
        import torch
        import omegaconf
        from nemo.collections.asr.models import ASRModel

        print("[ASR] loading parakeet-unified-en-0.6b …", flush=True)
        t0 = time.time()
        asr = ASRModel.restore_from(
            MODEL_PATH,
            map_location="cpu",
        )
        # Parakeet-unified ships without validation_ds; NeMo 3.1's transcribe()
        # dataloader setup reads cfg.validation_ds.use_start_end_token →
        # NoneType.get crash. Give it the key it expects.
        try:
            if asr.cfg.validation_ds is None:
                asr.cfg.validation_ds = omegaconf.DictConfig({"use_start_end_token": False})
        except Exception as e:
            print(f"[ASR] validation_ds patch skipped: {e}", flush=True)
        device = "cuda" if torch.cuda.is_available() else "cpu"
        dtype = torch.float16 if device == "cuda" else torch.float32
        if device == "cuda":
            # Wait for headroom instead of OOM-crashing into systemd's restart loop
            # (48 restarts in one session: the card was full when ASR loaded).
            need_mib = int(os.environ.get("ASR_MIN_FREE_MIB", "1700"))
            deadline = time.time() + float(os.environ.get("ASR_VRAM_WAIT_S", "600"))
            while True:
                free_mib = torch.cuda.mem_get_info()[0] // (1024 * 1024)
                if free_mib >= need_mib:
                    break
                if time.time() >= deadline:
                    raise RuntimeError(f"ASR needs {need_mib} MiB free VRAM, only {free_mib} MiB after wait")
                print(f"[ASR] waiting for VRAM: {free_mib} MiB free < {need_mib} MiB", flush=True)
                time.sleep(10)
        asr = asr.to(device=device, dtype=dtype).eval()
        MODEL = asr
        ADMIN_STATE = "loaded"
        print(f"[ASR] ready on {device}/{str(dtype).split('.')[-1]} in {time.time()-t0:.1f}s", flush=True)


def _transcribe(wav_path, **transcribe_kwargs):
    with MODEL_LOCK:
        # MEMORY FIX (2026-09-01): NeMo's transcribe() builds a fresh Lhotse
        # dataloader PER CALL with num_workers=8 + pin_memory — each call
        # forked 8 worker processes and pinned ~4-5GB of buffers, never fully
        # released. RSS climbed 1GB→5.6GB per call cycle → ASR health misses
        # during churn → watchdog restarted the service every ~8 minutes all
        # day (122 restarts by 11:15). Single 2-10s utterances don't need a
        # dataloader: batch_size=1, num_workers=0, channel_selector=None,
        # no lhotse. One-shot latency unchanged, memory flat.
        kwargs = dict(
            batch_size=1,
            num_workers=0,
            channel_selector=None,
            verbose=False,
        )
        kwargs.update(transcribe_kwargs)
        return MODEL.transcribe([wav_path], **kwargs)


def _get_text(result):
    """Extract text from NeMo transcribe() result (list / Hypothesis / str)."""
    if result is None:
        return ""
    if isinstance(result, list):
        result = result[0] if result else None
    if result is None:
        return ""
    if isinstance(result, list):
        result = result[0] if result else None
    if result is None:
        return ""
    if hasattr(result, "text"):
        return result.text or ""
    return str(result).strip()


def transcribe_audio(pcm_bytes, lang=None):
    """PCM16 LE bytes → text. Parakeet Unified is English-only."""
    if STREAMING_ENABLED:
        # ndarray input path — no temp WAV, no per-call Lhotse dataloader.
        # Cuts the ~1.2s fixed per-call overhead (2026-09-05).
        if len(pcm_bytes) % 2:
            pcm_bytes = pcm_bytes[:-1]
        audio = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        if audio.size == 0:
            return ""
        with MODEL_LOCK:
            result = MODEL.transcribe([audio], batch_size=1, num_workers=0)
        return _get_text(result)
    # Legacy fallback path (ASR_STREAMING=off):
    # Guard (2026-09-01): a client sending an odd-length binary frame (or a
    # non-multiple-of-2 accumulation) crashed every partial with
    # "buffer size must be a multiple of element size". Trim to even.
    if len(pcm_bytes) % 2:
        pcm_bytes = pcm_bytes[:-1]
    audio = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    if audio.size == 0:
        return ""
    if not sf.write:
        pass
    path = tempfile.mktemp(suffix=".wav", dir=os.environ["TMPDIR"])
    try:
        sf.write(path, audio, SAMPLE_RATE, subtype="PCM_16")
        result = _transcribe(path)
        return _get_text(result)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# ── HTTP admin ───────────────────────────────────────────────────────────────
class AdminHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        global ADMIN_STATE
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "state": ADMIN_STATE, "model": "parakeet-unified-en-0.6b", "uptime": time.time() - BOOT_TIME})
        elif self.path == "/admin/abort":
            self._send_json(200, {"status": "ok", "aborted": True})
        elif self.path == "/admin/load":
            ADMIN_STATE = "loaded"
            self._send_json(200, {"status": "ok", "state": "loaded"})
        elif self.path == "/admin/unload":
            ADMIN_STATE = "sleeping"
            self._send_json(200, {"status": "ok", "state": "sleeping"})
        elif self.path == "/admin/abort":
            ABORT_EVENT.set()
            self._send_json(200, {"status": "ok", "aborted": True})
        elif self.path == "/config":
            self._send_json(200, {"streaming": STREAMING_ENABLED})
        else:
            self._send_json(404, {"status": "error", "error": "not found"})

    def do_POST(self):
        global STREAMING_ENABLED
        if self.path == "/config":
            # F5 switch: ASR streaming partials on/off at runtime.
            try:
                n = int(self.headers.get("Content-Length", 0))
                b = json.loads(self.rfile.read(n) or b"{}")
                if "streaming" in b:
                    STREAMING_ENABLED = bool(b["streaming"])
                self._send_json(200, {"status": "ok",
                                      "streaming": STREAMING_ENABLED})
            except Exception as e:
                self._send_json(400, {"status": "error", "error": str(e)})
        else:
            self._send_json(404, {"status": "error", "error": "not found"})


def http_server_thread():
    # SUPERVISED (2026-09-01): the daemon thread died silently ~4min after
    # boot (listener unbound, process alive, WS still serving) → watchdog
    # saw health misses and restarted the whole service (96s reload each
    # time). serve_forever() can raise (socket races, fd exhaustion); wrap
    # it so the listener always comes back instead of dying forever.
    import traceback
    while True:
        try:
            server = ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), AdminHandler)
            server.daemon_threads = True
            server.request_queue_size = 32
            print(f"[HTTP] admin on http://127.0.0.1:{HTTP_PORT}/health", flush=True)
            server.serve_forever()
        except Exception as e:
            print(f"[HTTP] admin server died ({e}) — restarting in 2s", flush=True)
            traceback.print_exc()
            time.sleep(2)


# ── WebSocket ────────────────────────────────────────────────────────────────
PARTIAL_INTERVAL_SECONDS = 1.0
PARTIAL_MIN_SECONDS = 0.5


async def handle_websocket(websocket):
    pcm_buffer = bytearray()
    transcribing = False
    last_partial = ""
    last_partial_len = 0
    last_chunk_time = 0.0
    # STREAMING (2026-09-05): Tier A session — sliding-window partials,
    # full-buffer final, reuse when tail unchanged. See streaming.py.
    session = None
    if STREAMING_ENABLED:
        import streaming as _st
        session = _st.StreamingSession(
            transcriber=_st.make_nemo_transcriber(lambda: MODEL),
            sample_rate=SAMPLE_RATE, window_s=10.0,
            min_partial_s=0.5, cadence_s=1.2,
        )

    async def streaming_partial():
        """Non-blocking: dispatch transcriber to executor; send if changed."""
        nonlocal transcribing
        if transcribing or session is None:
            return
        if not session.pending():
            return
        transcribing = True
        loop = asyncio.get_event_loop()
        try:
            text = await loop.run_in_executor(None, session.partial)
        except Exception as e:
            print(f"[WS] Partial error: {e}", flush=True)
            return
        finally:
            transcribing = False
        if text is not None:
            print(f"[WS] Partial: {text!r}", flush=True)
            await websocket.send(json.dumps({"partial": text}))

    async def maybe_partial():
        # ASR streaming switch (F5): OFF suppresses every partial emit — finals
        # still land on end. One gate here covers BOTH paths (Tier A + legacy);
        # the old per-session check left the legacy path streaming anyway.
        if not STREAMING_ENABLED:
            return
        if session is not None:
            await streaming_partial()
            return
        nonlocal transcribing, last_partial, last_partial_len
        if transcribing:
            return
        if not pcm_buffer:
            return
        if len(pcm_buffer) < int(SAMPLE_RATE * PARTIAL_MIN_SECONDS):
            return
        if len(pcm_buffer) - last_partial_len < int(SAMPLE_RATE * PARTIAL_INTERVAL_SECONDS):
            return
        snapshot = bytes(pcm_buffer)
        transcribing = True
        try:
            text = await asyncio.get_event_loop().run_in_executor(None, transcribe_audio, snapshot)
        except Exception as e:
            print(f"[WS] Partial error: {e}", flush=True)
            return
        finally:
            transcribing = False
        if text and text != last_partial:
            last_partial = text
            last_partial_len = len(pcm_buffer)
            print(f"[WS] Partial: {text!r}", flush=True)
            await websocket.send(json.dumps({"partial": text}))

    try:
        while True:
            try:
                message = await asyncio.wait_for(websocket.recv(), timeout=0.5)
            except asyncio.TimeoutError:
                await maybe_partial()
                continue
            if isinstance(message, bytes):
                pcm_buffer.extend(message)
                if session is not None:
                    session.feed(message)
                now = time.monotonic()
                if now - last_chunk_time >= 0.2:
                    last_chunk_time = now
                    await maybe_partial()
            elif isinstance(message, str):
                try:
                    data = json.loads(message)
                    if data.get("type") == "end":
                        await maybe_partial()
                        if session is not None:
                            # Tier A final: full-buffer (or reuse when tail
                            # unchanged since the last partial).
                            text = await asyncio.get_event_loop().run_in_executor(None, session.finish)
                            print(f"[WS] Final: {text!r}", flush=True)
                            await websocket.send(json.dumps({"final": text}))
                            session.reset()
                        elif len(pcm_buffer) < 1600:
                            await websocket.send(json.dumps({"final": ""}))
                        else:
                            snapshot = bytes(pcm_buffer)
                            text = await asyncio.get_event_loop().run_in_executor(None, transcribe_audio, snapshot)
                            print(f"[WS] Final: {text!r}", flush=True)
                            await websocket.send(json.dumps({"final": text}))
                        pcm_buffer.clear()
                        last_partial = ""
                        last_partial_len = 0
                except Exception as e:
                    print(f"[WS] Parse error: {e}", flush=True)
    except websockets.exceptions.ConnectionClosed:
        pass
    except Exception as e:
        print(f"[WS] Error: {e}", flush=True)
    print("[WS] Client disconnected", flush=True)


async def main():
    await asyncio.get_event_loop().run_in_executor(None, load_model)

    # Quiet the "opening handshake failed" spam: raw TCP port-probers
    # (health checks, tui4 sysrow) connect+close with zero bytes and each
    # one logs a full traceback at ~2s cadence. Health consumers now use
    # :8766/health; this filter is defense-in-depth for any missed one.
    class _QuietHandshake(logging.Filter):
        def filter(self, record):
            return "opening handshake" not in record.getMessage()
    logging.getLogger("websockets.server").addFilter(_QuietHandshake())

    threading.Thread(target=http_server_thread, daemon=True).start()

    print(f"[WS] Listening on ws://127.0.0.1:{WS_PORT}/ws", flush=True)
    print(f"[ASR] mode: streaming={'on' if STREAMING_ENABLED else 'off'} (ASR_STREAMING env)", flush=True)
    async with websockets.serve(
        handle_websocket, "127.0.0.1", WS_PORT,
        ping_interval=20, ping_timeout=20,
    ) as _ws_server:
        for _s in _ws_server.sockets or []:
            try:
                _LISTEN_FDS.add(_s.fileno())
            except OSError:
                pass
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[ASR] shutdown", flush=True)
