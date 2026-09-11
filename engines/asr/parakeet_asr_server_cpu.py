#!/usr/bin/env python3
"""
Starlight Parakeet ASR Server — sherpa-onnx CPU (INT8 streaming 240ms)
======================================================================
Zero-GPU variant. Same contract as parakeet_asr_server.py:

- WS  ws://127.0.0.1:8765/ws  → PCM16 chunks → {"partial":...}/{"final":...}
- HTTP :8766 /health /admin/state /admin/load /admin/unload /admin/abort

True streaming via sherpa-onnx OnlineRecognizer (chunked transducer, 240ms
latency budget). Partials emit as they decode — no 1s re-transcribe loop.

Run: python3 -u parakeet_asr_server_cpu.py   (system python3, sherpa-onnx wheel)
"""
import asyncio, json, os, sys, threading, time, warnings, logging

# OMP/MKL pools must be capped BEFORE sherpa/onnx imports: the default
# 12-thread OpenMP pool saturates every core and starves the asyncio
# thread → WS keepalive pings time out → connections die mid-speech.
for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ[_v] = "4"  # hard set — setdefault lost to an inherited env
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import numpy as np
import websockets

warnings.filterwarnings("ignore")

MODEL_DIR = os.environ.get(
    "ASR_MODEL_DIR", "/opt/starlight-venvs/models/zipformer-en-20M")
SAMPLE_RATE = 16000


def _pick(prefix: str) -> str:
    """Model file by prefix, int8 preferred (zipformer naming differs from
    parakeet's flat encoder/decoder/joiner.int8.onnx)."""
    cands = sorted(f for f in os.listdir(MODEL_DIR)
                   if f.startswith(prefix) and f.endswith(".onnx"))
    return os.path.join(MODEL_DIR, next(
        (c for c in cands if "int8" in c), cands[0]))

ADMIN_STATE = "booting"
BOOT_TIME = time.time()
STREAMING_ENABLED = True  # F5 switch; POST /config {"streaming": bool}
ABORT_EVENT = threading.Event()
HTTP_PORT = 8766
WS_PORT = 8765
RECOGNIZER = None
DECODE_POOL = None


def load_model():
    global ADMIN_STATE, RECOGNIZER
    import sherpa_onnx
    print(f"[ASR] loading CPU model from {MODEL_DIR} …", flush=True)
    t0 = time.time()
    RECOGNIZER = sherpa_onnx.OnlineRecognizer.from_transducer(
        tokens=os.path.join(MODEL_DIR, "tokens.txt"),
        encoder=_pick("encoder"),
        decoder=_pick("decoder"),
        joiner=_pick("joiner"),
        num_threads=4,
        sample_rate=SAMPLE_RATE,
        feature_dim=80,
        provider="cpu",
    )
    ADMIN_STATE = "loaded"
    print(f"[ASR] ready on CPU in {time.time()-t0:.1f}s", flush=True)


def http_server_thread():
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
                self._send_json(200, {"status": "ok", "state": ADMIN_STATE, "model": f"{os.path.basename(MODEL_DIR)} (sherpa-onnx CPU)", "uptime": time.time() - BOOT_TIME})
            elif self.path == "/admin/state":
                self._send_json(200, {"status": "ok", "state": ADMIN_STATE})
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
                    self._send_json(200, {"status": "ok", "streaming": STREAMING_ENABLED})
                except Exception as e:
                    self._send_json(400, {"status": "error", "error": str(e)})
            else:
                self._send_json(404, {"status": "error", "error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), AdminHandler)
    print(f"[HTTP] admin on http://127.0.0.1:{HTTP_PORT}/health", flush=True)
    server.serve_forever()


def _drain(recognizer, stream):
    """Decode every ready frame (blocking; call from an executor)."""
    while recognizer.is_ready(stream):
        recognizer.decode_stream(stream)


async def handle_websocket(websocket):
    """Streaming ASR session using sherpa OnlineStream — true incremental decoding."""
    recognizer = RECOGNIZER
    if recognizer is None:
        await websocket.send(json.dumps({"final": ""}))
        return

    stream = recognizer.create_stream()
    last_text = ""
    last_emit = time.monotonic()
    pcm_since_final = 0

    loop = asyncio.get_event_loop()
    try:
        while True:
            try:
                message = await asyncio.wait_for(websocket.recv(), timeout=0.05)
            except asyncio.TimeoutError:
                # No new audio: drain what we have, emit partial if changed.
                # Decode runs in the default executor — inline ONNX decode
                # here blocks the event loop, starving keepalive pings and
                # killing the connection mid-speech (2026-09-11).
                await loop.run_in_executor(None, _drain, recognizer, stream)
                text = recognizer.get_result(stream)
                if text and text != last_text and STREAMING_ENABLED:
                    await websocket.send(json.dumps({"partial": text}))
                    last_text = text
                continue
            if isinstance(message, bytes):
                samples = np.frombuffer(message, dtype=np.int16).astype(np.float32) / 32768.0
                stream.accept_waveform(SAMPLE_RATE, samples)
                pcm_since_final += len(message) / 2
                # decode as much as the chunks allow — off the event loop
                await loop.run_in_executor(None, _drain, recognizer, stream)
                text = recognizer.get_result(stream)
                now = time.monotonic()
                if text and text != last_text and now - last_emit > 0.15 and STREAMING_ENABLED:
                    await websocket.send(json.dumps({"partial": text}))
                    last_text = text
                    last_emit = now
                # yield between chunks: a firehose client (tui4 pushing
                # faster than realtime) could otherwise spin send+decode
                # long enough to trip the client's keepalive ping
                await asyncio.sleep(0)
            elif isinstance(message, str):
                try:
                    data = json.loads(message)
                except json.JSONDecodeError:
                    continue
                if data.get("type") == "end":
                    stream.input_finished()
                    await loop.run_in_executor(None, _drain, recognizer, stream)
                    text = recognizer.get_result(stream) or ""
                    await websocket.send(json.dumps({"final": text}))
                    # reset per-utterance tracker
                    last_text = ""
                    pcm_since_final = 0
    except websockets.exceptions.ConnectionClosed:
        pass
    except Exception as e:
        print(f"[WS] Error: {e}", flush=True)
    print("[WS] Client disconnected", flush=True)


async def main():
    loop = asyncio.get_event_loop()
    import concurrent.futures as _cf
    global DECODE_POOL
    # single decode worker: ONNX already runs num_threads=4 internally;
    # a 1-slot pool keeps decodes serialized instead of piling up.
    DECODE_POOL = _cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="asr-decode")
    loop.set_default_executor(DECODE_POOL)
    await loop.run_in_executor(None, load_model)

    threading.Thread(target=http_server_thread, daemon=True).start()
    print(f"[WS] Listening on ws://127.0.0.1:{WS_PORT}/ws", flush=True)
    async with websockets.serve(
        handle_websocket, "127.0.0.1", WS_PORT,
        ping_interval=20, ping_timeout=60,
    ):
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[ASR] shutdown", flush=True)
