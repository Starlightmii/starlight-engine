#!/usr/bin/env python3
"""
🌙 Starlight OmniVoice TTS Server v1.0 — realtime omnilingual voice engine.

Drop-in replacement for moonlight_server.py (GPT-SoVITS) on port 9880.
Same HTTP contract so voice_loop.py / engine.py / HUD work unchanged:

  GET  /health      -> {"status":"ok","voices_loaded":[...],"vram_mb":N,"port":9880}
  GET  /voices      -> voice registry info
  POST /begin_turn  -> {"turn_id": N}
  GET  /turn        -> {"turn_id": N}
  POST /stop        -> stop playback, bump turn id
  POST /say         -> {"text","voice","play","turn_id","seq","emotion","instruct"}
  POST /synthesize  -> {"text","voice","emotion","instruct"} -> WAV bytes
  POST /preload     -> {"voice": "..."}
  POST /unload      -> {"voice": "..."}

Voices:
  qiqi / mi      — zero-shot clone prompts (pre-encoded .pt, no Whisper at runtime)
  design         — voice design via "instruct" ("female, british accent, whisper")
  auto           — model picks a voice

Emotion engine: pass "emotion":"happy|excited|calm|sad|whisper|playful|
surprised|thoughtful|neutral" or "emotion":"auto" to detect from text.
Maps to OmniVoice instruct attributes + non-verbal tags + pacing.

Perf (RTX 3050 6GB, FlashInfer): RTF ~0.10 clone @16 steps => 10x realtime.
"""
import os
import sys
import json
import time
import queue
import threading
import tempfile
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.pop("PYTHONPATH", None)
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("CUDA_VISIBLE_DEVICES", "0")

PORT = 9880
MODEL_DIR = os.environ.get("OMNIVOICE_MODEL", "/opt/starlight-venvs/models/OmniVoice")
PROMPT_DIR = os.environ.get("OMNIVOICE_PROMPTS",
                            os.path.join(os.path.dirname(os.path.abspath(__file__)), "omnivoice_prompts"))
NUM_STEP = int(os.environ.get("OMNIVOICE_STEPS", "16"))
USE_FLASHINFER = os.environ.get("OMNIVOICE_FLASHINFER", "1") != "0"

# ── Voice registry ──────────────────────────────────────────────────
VOICE_DEFS = {
    "qiqi": {
        "kind": "clone", "prompt": "qiqi_voice.pt",
        "ref_audio": "/home/starlight/.hermes/moonlight-tts/qiqi_tts/ref_audio/ref.wav",
        "ref_text": "i forgot my umbrella again",
        "persona": "female, young adult",
    },
    "mi": {
        "kind": "clone", "prompt": "mi_voice.pt",
        "ref_audio": "/home/starlight/.hermes/moonlight-tts/mi_tts/ref_audio/ref.wav",
        "ref_text": "One client, two clients, three clients.",
        "persona": "female",
    },
    "zerotwo": {
        "kind": "clone", "prompt": "zerotwo_voice.pt",
        "ref_audio": "/home/starlight/.hermes/moonlight-tts/zerotwo_tts/ref_audio/ref.wav",
        "ref_text": "Is that how you feel, darling? Because I'm the opposite.",
        "persona": "female, young adult",
    },
    "design": {"kind": "design", "persona": "female"},
    "auto": {"kind": "auto", "persona": ""},
}

# ── Emotion engine ──────────────────────────────────────────────────
# emotion -> (instruct attributes, non-verbal prefix tag, speed factor)
# NOTE: instruct vocabulary is strictly validated by the model. Valid English
# items: female, male, child, teenager, young adult, middle-aged, elderly,
# very low/low/moderate/high/very high pitch, whisper, <nationality> accent.
# Emotion beyond that is carried by non-verbal tags + speed.
EMOTIONS = {
    "neutral":    ("",                None,             1.0),
    "happy":      ("high pitch",      None,             1.05),
    "excited":    ("very high pitch", None,             1.12),
    "calm":       ("low pitch",       None,             0.95),
    "sad":        ("low pitch",       "[sigh] ",        0.88),
    "whisper":    ("whisper",         None,             0.95),
    "playful":    ("high pitch",      "[laughter] ",    1.08),
    "surprised":  ("high pitch",      "[surprise-ah] ", 1.1),
    "thoughtful": ("moderate pitch",  None,             0.92),
    "affectionate": ("low pitch",     None,             0.95),
}

_EMOTE_KEYWORDS = {
    "excited": ("awesome", "amazing", "wow", "incredible", "let's go", "woohoo", "yay", "finally"),
    "happy": ("great", "nice", "good", "glad", "love", "fun", "cool", "thanks", "thank you", "😊", "😄", "❤"),
    "sad": ("sorry", "unfortunately", "failed", "miss", "sad", "lost", "😢", "😔"),
    "surprised": ("whoa", "oh no", "really?", "no way", "unexpected", "😮", "😲"),
    "playful": ("hehe", "haha", "teehee", "😉", "😏", "maybe", "perhaps"),
    "whisper": ("shh", "quietly", "secret", "whisper"),
    "thoughtful": ("hmm", "let me think", "interesting", "wonder", "perhaps"),
    "affectionate": ("care", "dear", "sweet", "❤", "love you"),
}


def detect_emotion(text: str) -> str:
    """Heuristic emotion detection from text (punctuation + keywords)."""
    low = text.lower()
    scores = {}
    for emo, words in _EMOTE_KEYWORDS.items():
        s = sum(1 for w in words if w in low)
        if s:
            scores[emo] = s
    if text.count("!") >= 2:
        scores["excited"] = scores.get("excited", 0) + 1
    if text.rstrip().endswith("?") and not scores:
        return "thoughtful"
    if "..." in text and not scores:
        return "thoughtful"
    if not scores:
        return "neutral"
    return max(scores, key=scores.get)


def apply_emotion(text: str, voice: str, emotion: str):
    """Return (text, extra_instruct, speed, resolved_emotion)."""
    if emotion in (None, "", "none"):
        return text, "", None, None
    if emotion == "auto":
        emotion = detect_emotion(text)
    if emotion not in EMOTIONS:
        return text, "", None, None
    attrs, tag, speed = EMOTIONS[emotion]
    if tag and not text.startswith("["):
        text = tag + text
    return text, attrs, speed, emotion


# ── Globals ─────────────────────────────────────────────────────────
model = None
prompts = {}          # voice -> VoiceClonePrompt
turn_id = 0
turn_lock = threading.Lock()
stop_flag = threading.Event()
play_queue = queue.PriorityQueue()   # (seq, arrival, item)
play_thread = None
gen_lock = threading.Lock()          # single-stream GPU generation
stats = {"synths": 0, "errors": 0, "last_rtf": None, "last_gen_ms": None}


def log(msg):
    print(f"[OmniVoice] {msg}", flush=True)


def load_model():
    global model
    import torch
    from omnivoice import OmniVoice
    t0 = time.time()
    log(f"loading model from {MODEL_DIR} ...")
    model = OmniVoice.from_pretrained(MODEL_DIR, device_map="cuda:0", dtype=torch.float16)
    if USE_FLASHINFER:
        try:
            from omnivoice.models.omnivoice_flashinfer import apply_flashinfer
            apply_flashinfer(model)
            log("FlashInfer acceleration ON")
        except Exception as e:
            log(f"FlashInfer unavailable ({e}) — baseline kernels")
    log(f"model loaded in {time.time()-t0:.1f}s")


def ensure_prompts():
    """Load or create clone prompts for all clone voices."""
    from omnivoice import VoiceClonePrompt
    os.makedirs(PROMPT_DIR, exist_ok=True)
    for name, d in VOICE_DEFS.items():
        if d["kind"] != "clone":
            continue
        path = os.path.join(PROMPT_DIR, d["prompt"])
        if os.path.exists(path):
            prompts[name] = VoiceClonePrompt.load(path)
            log(f"prompt '{name}' loaded from {path}")
        else:
            t0 = time.time()
            prompts[name] = model.create_voice_clone_prompt(
                ref_audio=d["ref_audio"], ref_text=d["ref_text"])
            prompts[name].save(path)
            log(f"prompt '{name}' created+saved in {time.time()-t0:.1f}s")


def generate(text, voice="qiqi", emotion=None, instruct=None,
             num_step=None, speed=None):
    """Core generation. Returns (audio_np, sr, gen_ms, audio_dur)."""
    import numpy as np
    voice = voice if voice in VOICE_DEFS else "qiqi"
    vdef = VOICE_DEFS[voice]

    text, emo_attrs, emo_speed, resolved_emo = apply_emotion(text, voice, emotion)

    kw = {"text": text, "num_step": num_step or NUM_STEP}
    if vdef["kind"] == "clone" and voice in prompts:
        kw["voice_clone_prompt"] = prompts[voice]
    # instruct: explicit > emotion attrs > voice persona (design/clone-stability)
    parts = [p for p in (instruct, emo_attrs) if p]
    if parts:
        kw["instruct"] = ", ".join(parts)
    elif vdef["kind"] == "design":
        kw["instruct"] = vdef["persona"]
    spd = speed or emo_speed
    if spd and abs(spd - 1.0) > 0.01:
        kw["speed"] = spd

    with gen_lock:
        t0 = time.time()
        audio = model.generate(**kw)
        import torch
        torch.cuda.synchronize()
        gen_ms = (time.time() - t0) * 1000
    wav = np.asarray(audio[0], dtype=np.float32)
    dur = len(wav) / 24000
    return wav, 24000, gen_ms, dur, resolved_emo


# ── Playback (sounddevice, seq-ordered per turn) ───────────────────
def player_loop():
    import sounddevice as sd
    while True:
        seq, arrival, item = play_queue.get()
        if item is None:
            continue
        my_turn, wav, sr = item
        with turn_lock:
            if my_turn != turn_id:
                log(f"dropping stale audio (turn {my_turn} != {turn_id})")
                continue
        if stop_flag.is_set():
            continue
        try:
            sd.play(wav, sr, blocking=True)
        except Exception as e:
            log(f"playback error: {e}")


def stop_playback():
    global turn_id
    try:
        import sounddevice as sd
        sd.stop()
    except Exception:
        pass
    stop_flag.set()
    with turn_lock:
        turn_id += 1
    # drain queue
    while not play_queue.empty():
        try:
            play_queue.get_nowait()
        except queue.Empty:
            break
    stop_flag.clear()


# ── HTTP ────────────────────────────────────────────────────────────
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _wav(self, wav_bytes):
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(wav_bytes)))
        self.end_headers()
        self.wfile.write(wav_bytes)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n))
        except Exception:
            return {}

    def do_GET(self):
        if self.path == "/health":
            import torch
            self._json({
                "status": "ok",
                "engine": "omnivoice",
                "voices_loaded": sorted(prompts.keys()),
                "voices": sorted(VOICE_DEFS.keys()),
                "vram_mb": int(torch.cuda.memory_allocated() / 1e6),
                "port": PORT,
                "num_step": NUM_STEP,
                "flashinfer": USE_FLASHINFER,
                "stats": stats,
            })
        elif self.path == "/voices":
            self._json({k: {"kind": v["kind"], "persona": v["persona"],
                            "prompt_loaded": k in prompts}
                        for k, v in VOICE_DEFS.items()})
        elif self.path == "/turn":
            with turn_lock:
                self._json({"turn_id": turn_id})
        elif self.path == "/emotions":
            self._json({"emotions": sorted(EMOTIONS.keys()), "auto": True})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        global turn_id
        try:
            if self.path == "/begin_turn":
                self._body()
                stop_playback()
                with turn_lock:
                    self._json({"turn_id": turn_id})
            elif self.path == "/stop":
                self._body()
                stop_playback()
                self._json({"status": "stopped"})
            elif self.path == "/say":
                self.handle_say()
            elif self.path == "/synthesize":
                self.handle_synthesize()
            elif self.path in ("/preload", "/unload"):
                b = self._body()
                self._json({"status": "ok", "voice": b.get("voice"),
                            "note": "omnivoice keeps all prompts resident"})
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:
            traceback.print_exc()
            try:
                self._json({"error": str(e)}, 500)
            except Exception:
                pass

    def handle_say(self):
        b = self._body()
        text = (b.get("text") or "").strip()
        if not text:
            return self._json({"error": "empty text"}, 400)
        voice = b.get("voice", "qiqi")
        play = b.get("play", True)
        req_turn = b.get("turn_id")
        seq = b.get("seq") or 0
        emotion = b.get("emotion")
        instruct = b.get("instruct")

        with turn_lock:
            if req_turn is not None and req_turn != turn_id:
                return self._json({"status": "stale", "dropped": True})
            my_turn = turn_id

        try:
            wav, sr, gen_ms, dur, resolved_emo = generate(
                text, voice, emotion=emotion, instruct=instruct)
        except Exception as e:
            stats["errors"] += 1
            traceback.print_exc()
            return self._json({"error": str(e)}, 500)

        stats["synths"] += 1
        stats["last_gen_ms"] = int(gen_ms)
        stats["last_rtf"] = round((gen_ms / 1000) / max(dur, 1e-3), 3)

        if play:
            play_queue.put((seq, time.time(), (my_turn, wav, sr)))
        self._json({"status": "ok", "voice": voice, "emotion": resolved_emo,
                    "gen_ms": int(gen_ms), "duration": round(dur, 2),
                    "rtf": stats["last_rtf"], "played": bool(play)})

    def handle_synthesize(self):
        import io
        import soundfile as sf
        b = self._body()
        text = (b.get("text") or "").strip()
        if not text:
            return self._json({"error": "empty text"}, 400)
        try:
            wav, sr, gen_ms, dur, resolved_emo = generate(
                text, b.get("voice", "qiqi"),
                emotion=b.get("emotion"), instruct=b.get("instruct"),
                num_step=int(b.get("num_step") or NUM_STEP))
        except Exception as e:
            stats["errors"] += 1
            traceback.print_exc()
            return self._json({"error": str(e)}, 500)
        stats["synths"] += 1
        buf = io.BytesIO()
        sf.write(buf, wav, sr, format="WAV")
        self._wav(buf.getvalue())


def main():
    global play_thread
    load_model()
    ensure_prompts()
    # warmup so first real sentence is instant
    try:
        generate("Warmup.", "qiqi", num_step=8)
        log("warmup done")
    except Exception as e:
        log(f"warmup failed: {e}")
    play_thread = threading.Thread(target=player_loop, daemon=True)
    play_thread.start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    log(f"🌙 OmniVoice TTS ready on :{PORT} — voices: {sorted(VOICE_DEFS)} "
        f"(steps={NUM_STEP}, flashinfer={USE_FLASHINFER})")
    srv.serve_forever()


if __name__ == "__main__":
    main()
