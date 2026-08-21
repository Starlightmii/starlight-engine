#!/usr/bin/env python3
"""WebSocket ASR Server — CPU-only, live transcription.
Runs on 127.0.0.1:8765
- GET /health -> JSON status
- WS /ws -> streams PCM16 LE audio, returns {"partial":"..."}, {"final":"..."}

Loads Nemotron 3.5 ASR 0.6B ON CPU — no GPU needed.

Run: /run/media/starlight/Data Storage/MOONLIGHT V2/.venv/bin/python3 -u ~/.hermes/scripts/nemotron_webserver_cpu.py
"""

import asyncio, json, os, re, sys, tempfile, threading, time, warnings, logging, struct, subprocess
import numpy as np
import soundfile as sf
import torch
import websockets

warnings.filterwarnings('ignore')
os.environ['NEMO_LOG_LEVEL'] = 'ERROR'
os.environ['HYDRA_FULL_ERROR'] = '0'
os.environ['NEMO_ONELOGGER_DISABLE'] = '1'
os.environ['TOKENIZERS_PARALLELISM'] = 'false'
# §cleanup — dedicated ASR scratch dir, wiped at startup so NeMo checkpoint
# extractions (~2.4GB each) never accumulate across restarts.
_ASR_SCRATCH = '/home/starlight/tmp/asr-scratch'
import shutil as _shutil
if os.path.isdir(_ASR_SCRATCH):
    _shutil.rmtree(_ASR_SCRATCH, ignore_errors=True)
os.makedirs(_ASR_SCRATCH, exist_ok=True)
os.environ['TMPDIR'] = _ASR_SCRATCH

sys.path.insert(0, "/run/media/starlight/Data Storage/MOONLIGHT V2/.venv/lib/python3.11/site-packages")
sys.path.insert(0, "/run/media/starlight/Data Storage/MOONLIGHT V2/Moonlight")
sys.path.insert(0, "/home/starlight/.hermes/scripts")

for name in ['nemo', 'pytorch_lightning', 'lhotse', 'omegaconf', 'hydra']:
    logging.getLogger(name).setLevel(logging.ERROR)

# ── Health body ──
HEALTH_BODY = json.dumps({
    "status": "ok", "model_loaded": True, "modelLoaded": True,
    "cuda_available": False, "cudaAvailable": False,
    "cuda_device": "cpu", "cudaDevice": "cpu",
    "backend": "nemotron-3.5-asr-streaming-0.6b-cpu", "listening": True
})

# ── Model load ──
print("Loading Nemotron ASR on CPU...", flush=True)
t0 = time.time()

from moonlight_asr_v2.listener import _apply_nemo_prompts_workaround
_apply_nemo_prompts_workaround(default_language="auto")
from nemo.collections.asr.models import ASRModel

NEMO_PATH = os.path.realpath(os.path.expanduser(
    '~/.cache/huggingface/hub/models--nvidia--nemotron-3.5-asr-streaming-0.6b/'
    'snapshots/f3d333391852ba876df169dcc9ba902d25b6ab0b/'
    'nemotron-3.5-asr-streaming-0.6b.nemo'))

model = ASRModel.restore_from(restore_path=NEMO_PATH, map_location='cpu')
print(f"  CPU load: {time.time()-t0:.0f}s", flush=True)

# NOTE: model stays on CPU — do NOT call .half().cuda().eval()
# The model is already in fp32 from restore; it works on CPU natively.

SAMPLE_RATE = 16000
LANGS = ['auto', 'en-US', 'hi-IN']

# ── Transcribe ──
def _transcribe(wav_path, target_lang='auto'):
    """Run model.transcribe. Returns list of Hypothesis."""
    devnull = os.open(os.devnull, os.O_WRONLY)
    old = os.dup(2)
    os.dup2(devnull, 2)
    os.close(devnull)
    try:
        return model.transcribe(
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
    """Transcribe PCM16 LE audio bytes."""
    audio_i16 = np.frombuffer(pcm_bytes, dtype=np.int16)
    if audio_i16.size == 0:
        return ""
    audio_float = np.clip(audio_i16.astype(np.float32) / 32768.0, -1.0, 1.0)
    tmp_wav = tempfile.NamedTemporaryFile(suffix=".wav", delete=False, dir="/home/starlight/tmp")
    tmp_name = tmp_wav.name
    tmp_wav.close()
    sf.write(tmp_name, audio_float, SAMPLE_RATE, subtype='FLOAT')
    try:
        for locale in LANGS:
            try:
                result = _transcribe(tmp_name, target_lang=locale)
                text = _get_text(result)
                if text:
                    return text
            except Exception as e:
                print(f"  [{locale}] {e}", flush=True)
                continue
        return ""
    finally:
        try:
            os.unlink(tmp_name)
        except:
            pass

# ── WebSocket Handler ──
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
    import websockets
    print(f"Server on ws://127.0.0.1:8765/ws  —  health at /health", flush=True)
    async with websockets.serve(
        handle_websocket, "127.0.0.1", 8765,
        ping_interval=20, ping_timeout=20,
    ):
        await asyncio.Future()

if __name__ == "__main__":
    asyncio.run(main())
