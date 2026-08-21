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
from websockets.http11 import Response as _WSResponse
from websockets.datastructures import Headers as _WSHeaders

warnings.filterwarnings('ignore')
os.environ['NEMO_LOG_LEVEL'] = 'ERROR'
os.environ['HYDRA_FULL_ERROR'] = '0'
os.environ['NEMO_ONELOGGER_DISABLE'] = '1'
os.environ['TOKENIZERS_PARALLELISM'] = 'false'
os.environ['PYTORCH_CUDA_ALLOC_CONF'] = 'expandable_segments:True'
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
    """Transcribe PCM16 LE audio bytes via GPU FP16 (fast en-US path for partials)."""
    if ADMIN_STATE != "loaded" or MODEL is None:
        return ""
    audio_i16 = np.frombuffer(pcm_bytes, dtype=np.int16)
    if audio_i16.size == 0:
        return ""
    audio_float = np.clip(audio_i16.astype(np.float32) / 32768.0, -1.0, 1.0)
    return _transcribe_numpy(audio_float)


def transcribe_audio_smart(pcm_bytes, en_hint=""):
    """N2: dual-language (en-US + hi-IN) transcription for FINALS.

    en_hint: the en-US hypothesis already computed for live partials — reused
    to avoid a redundant second en-US pass.
    """
    if ADMIN_STATE != "loaded" or MODEL is None:
        return en_hint
    audio_i16 = np.frombuffer(pcm_bytes, dtype=np.int16)
    if audio_i16.size == 0:
        return en_hint
    audio_float = np.clip(audio_i16.astype(np.float32) / 32768.0, -1.0, 1.0)
    return _transcribe_numpy_smart(audio_float, en_hint=en_hint)


def _has_devanagari(text):
    return any('\u0900' <= c <= '\u097F' for c in text)


def _latin_ratio(text):
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
    latin = sum(1 for c in letters if ord(c) < 0x250)
    return latin / len(letters)


# High-frequency English words — used to tell real English apart from the
# hi-IN model's Devanagari *transliteration* of English speech.
# Expanded 2026-08-16 with voice-command vocabulary so real commands
# ("open the file manager", "play some music") score high and can skip the
# redundant hi-IN final pass (~0.3s saved on the 80% English case).
_EN_WORDS = {
    "the", "a", "an", "is", "are", "was", "were", "be", "am", "i", "you", "he",
    "she", "it", "we", "they", "to", "of", "and", "or", "in", "on", "at", "for",
    "with", "this", "that", "my", "your", "his", "her", "its", "our", "their",
    "hello", "hi", "hey", "how", "what", "when", "where", "who", "why", "do",
    "does", "did", "can", "could", "will", "would", "should", "have", "has",
    "had", "not", "no", "yes", "please", "thank", "thanks", "today", "tomorrow",
    "good", "morning", "night", "time", "help", "want", "need", "like", "know",
    "get", "make", "go", "come", "see", "tell", "say", "said", "me", "so", "if",
    "there", "here", "now", "then", "very", "really", "just", "about", "okay",
    # Voice-command actions
    "open", "close", "play", "pause", "stop", "resume", "next", "previous",
    "skip", "restart", "start", "run", "launch", "show", "hide", "search",
    "find", "set", "turn", "switch", "toggle", "increase", "decrease", "raise",
    "lower", "mute", "unmute", "shuffle", "repeat",
    # Voice-command objects
    "file", "files", "manager", "folder", "browser", "music", "song", "songs",
    "track", "video", "volume", "sound", "app", "apps", "window", "settings",
    "terminal", "editor", "camera", "bluetooth", "wifi", "screen", "brightness",
    # Common apps / services
    "firefox", "chrome", "spotify", "youtube", "google",
    # Misc conversational + status
    "all", "systems", "online", "offline", "ready", "sure", "sorry", "maybe",
    "right", "left", "up", "down", "more", "less", "again", "back", "forward",
    "wait", "listen", "listening", "hearing", "working", "done", "great",
    "fine", "cool", "nice", "love", "darling", "starlight",
}


def _english_score(text):
    """Fraction of lowercase words that are common English words."""
    words = [w for w in re.split(r'[^a-zA-Z]+', text.lower()) if w]
    if not words:
        return 0.0
    hits = sum(1 for w in words if w in _EN_WORDS)
    return hits / len(words)


def _pick_best(en, hi):
    """N2: choose between en-US and hi-IN hypotheses.

    User speaks ~80% English / 20% Hindi. The hi-IN model happily transliterates
    English speech into Devanagari, so Devanagari output alone does NOT mean the
    utterance is Hindi. Rule: prefer en-US whenever it reads like real English;
    only fall back to hi-IN when en-US clearly failed (empty / no English words).
    """
    if en and _english_score(en) >= 0.2:
        return en          # reads like English — trust it (covers 80% case)
    if hi and _has_devanagari(hi):
        return hi          # en-US failed, genuine Devanagari Hindi available
    return en or hi        # last resort: whichever is non-empty


def _transcribe_numpy(audio_float):
    """Run NeMo transcribe on a float32 numpy array (no temp WAV file).

    Fast path: en-US only (used for live partials).
    """
    if ADMIN_STATE != "loaded" or MODEL is None:
        return ""
    if audio_float.size == 0:
        return ""
    with MODEL_LOCK:
        try:
            result = MODEL.transcribe(
                [audio_float],
                target_lang="en-US",
                batch_size=1, verbose=False, num_workers=0,
            )
            return _get_text(result)
        except Exception as e:
            print(f"  [en-US] {e}", flush=True)
    return ""


def _transcribe_numpy_smart(audio_float, en_hint=""):
    """N2: dual-language final — user speaks 80% English + 20% Hindi.

    Efficient: reuses the en-US hypothesis already computed for live partials
    (passed as en_hint), then runs ONE extra hi-IN pass and picks the better:
      - hi-IN wins when it produces Devanagari (real Hindi content)
      - en-US wins for Latin-script output (English or romanized Hinglish)
    Fixes the bug where en-US-only partials short-circuited hi-IN, leaving
    Hindi speech with an English-garbage final.
    """
    if ADMIN_STATE != "loaded" or MODEL is None:
        return en_hint
    if audio_float.size == 0:
        return en_hint

    en = en_hint
    if not en:
        with MODEL_LOCK:
            try:
                result = MODEL.transcribe([audio_float], target_lang="en-US",
                                          batch_size=1, verbose=False, num_workers=0)
                en = _get_text(result)
            except Exception as e:
                print(f"  [en-US] {e}", flush=True)
                en = ""

    # Fast path (2026-08-16): if the en-US hypothesis already reads like real
    # English (high-frequency-word score >= 0.2), skip the hi-IN pass entirely.
    # The hi-IN model only transliterates English into Devanagari garbage in
    # this case, and _pick_best would have chosen en anyway. Saves ~0.3s on
    # the ~80% English case. Genuine Hindi speech scores low here (Devanagari
    # has no Latin letters) so it still gets the full dual-language treatment.
    if en and _english_score(en) >= 0.2:
        return en

    hi = ""
    with MODEL_LOCK:
        try:
            result = MODEL.transcribe([audio_float], target_lang="hi-IN",
                                      batch_size=1, verbose=False, num_workers=0)
            hi = _get_text(result)
        except Exception as e:
            print(f"  [hi-IN] {e}", flush=True)
            hi = ""

    return _pick_best(en, hi)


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
                            # T4: reuse the last partial's en-US hypothesis when the
                            # buffer barely grew (< 0.5s of new audio) — avoids a
                            # redundant full en-US re-transcription.
                            # N2: ALWAYS run the smart dual-language final (one extra
                            # hi-IN pass) so Hindi speech isn't stuck with an
                            # English-garbage result. en_hint reuses the partial.
                            new_audio = len(pcm_buffer) - last_partial_len
                            snapshot = bytes(pcm_buffer)
                            en_hint = last_partial if new_audio < int(SAMPLE_RATE * PARTIAL_MIN_SECONDS) else ""
                            text = await asyncio.get_event_loop().run_in_executor(
                                None, transcribe_audio_smart, snapshot, en_hint)
                            print(f"[WS] Final (smart, en_hint={'reused' if en_hint else 'fresh'}): {text!r}", flush=True)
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


def _process_request(connection, request):
    """Gracefully answer plain-HTTP probes on the WS port.

    Some health pollers send a plain HTTP GET (Connection: close) to :8765
    instead of upgrading to WebSocket. Without this hook the websockets server
    logs a full "opening handshake failed" traceback on every poll. Answer
    /health with a clean 200 JSON so pollers stay happy and the log stays clean.
    (added 2026-08-17)
    """
    try:
        path = request.path.split("?")[0]
        # Only intercept non-upgrade (plain HTTP) requests.
        upgrade = (request.headers.get("Upgrade") or "").lower()
        if upgrade == "websocket":
            return None  # real WS client — proceed with handshake
        if path == "/health":
            body = json.dumps({"status": "ok", "service": "starlight-asr-ws"}).encode()
            headers = _WSHeaders([("Content-Type", "application/json"),
                                  ("Content-Length", str(len(body)))])
            return _WSResponse(200, "OK", headers, body)
        # Any other plain-HTTP path: 404, no traceback.
        body = b'{"error":"not found"}'
        headers = _WSHeaders([("Content-Type", "application/json"),
                              ("Content-Length", str(len(body)))])
        return _WSResponse(404, "Not Found", headers, body)
    except Exception:
        return None  # fall through to default handling


async def main():
    await asyncio.get_event_loop().run_in_executor(None, load_model)
    t = threading.Thread(target=http_server_thread, daemon=True)
    t.start()
    print(f"[WS] Listening on ws://127.0.0.1:{WS_PORT}/ws", flush=True)
    async with websockets.serve(
        handle_websocket, "127.0.0.1", WS_PORT,
        ping_interval=20, ping_timeout=20,
        process_request=_process_request,
    ):
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
