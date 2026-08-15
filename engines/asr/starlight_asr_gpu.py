#!/usr/bin/env python3
"""
Starlight Nemotron ASR Server — GPU (FP16) + HTTP admin endpoints
================================================================
Runs on 127.0.0.1:8765 (WS) + :8766 (HTTP admin)

- WS  ws://127.0.0.1:8765/ws   → streaming transcription (PCM16 LE audio)
- HTTP http://127.0.0.1:8766/health      → JSON status
- HTTP http://127.0.0.1:8766/admin/load  → load model into VRAM (FP16)
- HTTP http://127.0.0.1:8766/admin/unload → mark sleeping (model stays in VRAM)
- HTTP http://127.0.0.1:8766/admin/state  → current state

Loads Nemotron 3.5 ASR Streaming 0.6B on GPU in FP16 mode for ~1.5GB VRAM
(vs ~5GB RAM on CPU). Streaming latency drops from 2.5s → ~300ms.

CRITICAL: ASR stays resident ALWAYS — never unload during conversation.
Unloading+reloading causes CUDA inference hang (weights load but forward pass hangs).

Run: <venv python> -u engines/asr/starlight_asr_gpu.py
"""
import asyncio, json, os, re, sys, tempfile, threading, time, warnings, logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import numpy as np
import soundfile as sf
import websockets

warnings.filterwarnings('ignore')
os.environ['NEMO_LOG_LEVEL'] = 'ERROR'
os.environ['HYDRA_FULL_ERROR'] = '0'
os.environ['NEMO_ONELOGGER_DISABLE'] = '1'
os.environ['TOKENIZERS_PARALLELISM'] = 'false'
os.environ['PYTORCH_CUDA_ALLOC_CONF'] = 'expandable_segments:True'
os.environ['TMPDIR'] = '/home/starlight/tmp'
os.makedirs('/home/starlight/tmp', exist_ok=True)

sys.path.insert(0, "/run/media/starlight/Data Storage/MOONLIGHT V2/.venv/lib/python3.11/site-packages")
sys.path.insert(0, "/run/media/starlight/Data Storage/MOONLIGHT V2/Moonlight")

for name in ['nemo', 'pytorch_lightning', 'lhotse', 'omegaconf', 'hydra']:
    logging.getLogger(name).setLevel(logging.ERROR)

SAMPLE_RATE = 16000
LANGS = ['en-US', 'hi-IN']  # English first — user speaks 80% English, 20% Hindi. Skip 'auto' (hallucinates Chinese)

# Admin state: "loaded" (model in memory, ready), "sleeping" (paused)
ADMIN_STATE = "loaded"
BOOT_TIME = time.time()
MODEL = None
MODEL_LOCK = threading.Lock()
HTTP_PORT = 8766
WS_PORT = 8765
DEVICE = "cuda"  # GPU FP16


def load_model():
    """Load Nemotron ASR model on GPU in FP16 (~1.5GB VRAM).
    Loads to CPU first to avoid peak VRAM during deserialization, then moves."""
    global MODEL
    if MODEL is not None:
        return
    print(f"Loading Nemotron ASR → {DEVICE.upper()} FP16 (2-step: CPU then GPU)...", flush=True)
    t0 = time.time()
    import torch
    from moonlight_asr_v2.listener import _apply_nemo_prompts_workaround
    _apply_nemo_prompts_workaround(default_language="en-US")  # English first, not auto (was hallucinating Chinese)
    from nemo.collections.asr.models import ASRModel
    NEMO_PATH = os.path.realpath(os.path.expanduser(
        '~/.cache/huggingface/hub/models--nvidia--nemotron-3.5-asr-streaming-0.6b/'
        'snapshots/f3d333391852ba876df169dcc9ba902d25b6ab0b/'
        'nemotron-3.5-asr-streaming-0.6b.nemo'))
    # Step 1: Load to CPU (avoids 3GB+ VRAM peak during deserialization)
    MODEL = ASRModel.restore_from(restore_path=NEMO_PATH, map_location='cpu')
    print(f"  CPU load: {time.time()-t0:.0f}s", flush=True)
    # Step 2: Convert to FP16 on CPU (cheaper than on GPU)
    MODEL = MODEL.half()
    # Step 3: Move to GPU
    t1 = time.time()
    MODEL = MODEL.cuda()
    MODEL = MODEL.eval()
    if torch.cuda.is_available():
        vram_mb = torch.cuda.memory_allocated() / 1024 / 1024
        print(f"  GPU transfer: {time.time()-t1:.0f}s | VRAM: {vram_mb:.0f} MB", flush=True)


def _transcribe(wav_path, target_lang='auto'):
    """Run model.transcribe. Returns list of Hypothesis."""
    devnull = os.open(os.devnull, os.O_WRONLY)
    old = os.dup(2)
    os.dup2(devnull, 2)
    os.close(devnull)
    try:
        return MODEL.transcribe(
            [wav_path],
            target_lang=target_lang,
            batch_size=1, verbose=False, num_workers=0
        )
    finally:
        os.dup2(old, 2)
        os.close(old)


def _get_text(result):
    """Extract clean text from transcribe result. Strips all lang tags."""
    hyp = result[0]
    text = getattr(hyp, 'text', str(hyp))
    for tag in ['<auto>', '<en-US>', '<hi-IN>', '<en>', '<hi>', '<ja-JP>']:
        text = text.replace(tag, '').strip()
    text = re.sub(r'\s*<[a-z]{2}(?:-[A-Z]{2})?>\s*', '', text).strip()
    return text


def transcribe_audio(pcm_bytes):
    """Transcribe PCM16 LE audio bytes via GPU FP16.

    T4: passes numpy directly to NeMo (skips WAV file write/delete I/O).
    """
    if ADMIN_STATE != "loaded" or MODEL is None:
        return ""
    audio_i16 = np.frombuffer(pcm_bytes, dtype=np.int16)
    if audio_i16.size == 0:
        return ""
    audio_float = np.clip(audio_i16.astype(np.float32) / 32768.0, -1.0, 1.0)
    return _transcribe_numpy(audio_float)


def _transcribe_numpy(audio_float):
    """Run NeMo transcribe on a float32 numpy array (no temp WAV file)."""
    if ADMIN_STATE != "loaded" or MODEL is None:
        return ""
    if audio_float.size == 0:
        return ""
    with MODEL_LOCK:
        for locale in LANGS:
            try:
                result = MODEL.transcribe(
                    [audio_float],
                    target_lang=locale,
                    batch_size=1, verbose=False, num_workers=0,
                )
                text = _get_text(result)
                if text:
                    return text
            except Exception as e:
                print(f"  [{locale}] {e}", flush=True)
                continue
    return ""


# ── HTTP Admin Endpoints ─────────────────────────────────────────────────────
class AdminHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        global ADMIN_STATE
        path = self.path.split("?")[0]

        if path == "/health":
            vram_mb = 0
            try:
                import torch
                if torch.cuda.is_available():
                    vram_mb = int(torch.cuda.memory_allocated() / 1024 / 1024)
            except Exception:
                pass
            self._send_json(200, {
                "status": "ok",
                "model_loaded": ADMIN_STATE == "loaded",
                "modelLoaded": ADMIN_STATE == "loaded",
                "state": ADMIN_STATE,
                "cuda_available": True,
                "cudaAvailable": True,
                "backend": "nemotron-3.5-asr-streaming-0.6b-gpu-fp16",
                "vram_mb": vram_mb,
                "listening": True,
                "uptime_s": round(time.time() - BOOT_TIME, 1),
            })

        elif path == "/admin/load":
            load_model()
            ADMIN_STATE = "loaded"
            print("[ADMIN] /admin/load → ready", flush=True)
            self._send_json(200, {"status": "ready", "state": ADMIN_STATE})

        elif path == "/admin/unload":
            # Mark sleeping — model stays in VRAM to avoid CUDA inference hang
            ADMIN_STATE = "sleeping"
            print("[ADMIN] /admin/unload → sleeping (model kept resident)", flush=True)
            self._send_json(200, {"status": "sleeping", "state": ADMIN_STATE})

        elif path == "/admin/state":
            self._send_json(200, {"state": ADMIN_STATE, "model_in_memory": MODEL is not None})

        else:
            self._send_json(404, {"error": "not found", "path": path})


def http_server_thread():
    server = ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), AdminHandler)
    server.daemon = True
    print(f"[HTTP] Admin on http://127.0.0.1:{HTTP_PORT}", flush=True)
    server.serve_forever()


# ── WebSocket Handler ────────────────────────────────────────────────────────
PARTIAL_INTERVAL_SECONDS = 1.0
PARTIAL_MIN_SECONDS = 0.5


async def handle_websocket(websocket):
    pcm_buffer = bytearray()
    transcribing = False
    last_partial = ""
    last_partial_len = 0
    last_chunk_time = 0.0

    async def maybe_partial():
        nonlocal transcribing, last_partial, last_partial_len
        if transcribing or not pcm_buffer:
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
                now = time.monotonic()
                if now - last_chunk_time >= 0.2:
                    last_chunk_time = now
                    await maybe_partial()
            elif isinstance(message, str):
                try:
                    data = json.loads(message)
                    if data.get("type") == "end":
                        await maybe_partial()
                        if len(pcm_buffer) < 1600:
                            await websocket.send(json.dumps({"final": ""}))
                        else:
                            # T4: reuse the last partial if the buffer barely grew
                            # since it was computed (< 0.5s of new audio). This
                            # avoids a redundant full re-transcription of the whole
                            # buffer, saving one full NeMo inference pass (~3-5s).
                            new_audio = len(pcm_buffer) - last_partial_len
                            if last_partial and new_audio < int(SAMPLE_RATE * PARTIAL_MIN_SECONDS):
                                text = last_partial
                                print(f"[WS] Final (reused partial): {text!r}", flush=True)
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
    t = threading.Thread(target=http_server_thread, daemon=True)
    t.start()
    print(f"[WS] Listening on ws://127.0.0.1:{WS_PORT}/ws", flush=True)
    async with websockets.serve(
        handle_websocket, "127.0.0.1", WS_PORT,
        ping_interval=20, ping_timeout=20,
    ):
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
