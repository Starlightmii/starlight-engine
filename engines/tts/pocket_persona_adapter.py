#!/usr/bin/env python3
"""Persona adapter: Kokoro-compatible :9881 API backed by Pocket TTS (:9890).

Why: voice_loop's T6 emergency fallback calls POST :9881/synthesize with JSON
{"voice","text"} expecting {"wav_hex"} (the old Kokoro contract). Pocket TTS
took :9881 with a different API (/tts multipart). This adapter keeps the OLD
contract so the failover code needs zero changes — and resolves voice names
through the persona registry, so the fallback speaks the same persona voices:
  qiqi      -> Pocket clone of Qiqi ref
  mi        -> Pocket built-in voice (lola) — Starlight's choice, GPT-SoVITS keeps
               the trained Hu Tao voice as primary
  zero_two  -> Pocket clone of real Zero Two ref audio
  (any other name -> qiqi)
"""
import json
import logging
import os
import sys
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "voice"))
try:
    from persona import pocket_ref, persona_names, load_workers  # noqa (registry-driven)
except ImportError:
    pocket_ref = None
    persona_names = lambda: ["moonlight", "mi", "zero_two"]
    load_workers = lambda: {}

PORT = 9881
POCKET = os.environ.get("POCKET_TTS_URL", "http://127.0.0.1:9890/tts")
MOONLIGHT_DIR = os.path.expanduser("~/.hermes/moonlight-tts")
LOG = logging.getLogger("pocket_adapter")
logging.basicConfig(level=logging.INFO, format="%(asctime)s pocket_adapter %(message)s")

# voice_id -> ("builtin", name) | ("ref_wav", path)
VOICE_REFS = {}


def load_refs():
    if pocket_ref is None:
        VOICE_REFS.update({
            "qiqi": ("ref_wav", os.path.join(MOONLIGHT_DIR, "qiqi_tts/ref_audio/ref.wav")),
            "mi": ("builtin", "lola"),
            "zero_two": ("ref_wav", os.path.join(MOONLIGHT_DIR, "zerotwo_tts/ref_audio/ref.wav")),
        })
        return
    for name in persona_names():
        mode, val = pocket_ref(name) or ("builtin", "lola")
        # voice_id from registry personas; map persona->voice id via yaml directly
        import yaml
        cfg = yaml.safe_load(open(os.path.join(MOONLIGHT_DIR, "voices.yaml")))
        vid = cfg["personas"][name]["voice_id"]
        VOICE_REFS[vid] = (mode, val)
    # Workers tier: all Pocket built-in voices, addressable by worker name
    for wname, wcfg in load_workers().items():
        VOICE_REFS[wname] = ("builtin", wcfg["pocket_voice"])


def pocket_tts(text: str, voice_id: str) -> bytes:
    """Synthesize via Pocket :9890. Returns WAV bytes."""
    entry = VOICE_REFS.get(voice_id, VOICE_REFS.get("qiqi"))
    boundary = uuid.uuid4().hex
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="text"\r\n\r\n{text}\r\n']
    if entry and entry[0] == "ref_wav":
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="voice_wav"; '
            f'filename="ref.wav"\r\nContent-Type: audio/wav\r\n\r\n')
        body = "".join(parts).encode() + open(entry[1], "rb").read() + f"\r\n--{boundary}--\r\n".encode()
    else:  # builtin voice name via voice_url
        name = entry[1] if entry else "lola"
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="voice_url"\r\n\r\n{name}\r\n')
        body = "".join(parts).encode() + f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(POCKET, data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    return urllib.request.urlopen(req, timeout=120).read()


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self._json({"status": "ok", "engine": "pocket_adapter",
                        "backend": POCKET, "voices": sorted(VOICE_REFS)})

    def do_POST(self):
        if self.path == "/synthesize":
            try:
                n = int(self.headers.get("Content-Length", 0))
                b = json.loads(self.rfile.read(n) or b"{}")
                text = (b.get("text") or "").strip()
                voice = b.get("voice", "qiqi")
                if not text:
                    return self._json({"error": "empty text"}, 400)
                wav = pocket_tts(text, voice)
                LOG.info("spoke %d bytes for voice=%s", len(wav), voice)
                # Kokoro-legacy shape (voice_loop T6 expects wav_hex)
                self._json({"status": "ok", "voice": voice,
                            "engine": "pocket_fallback", "wav_hex": wav.hex()})
            except Exception as e:
                LOG.error("synthesize failed: %s", e)
                self._json({"status": "error", "error": str(e)}, 500)

    def log_message(self, *a):  # quiet default request logging
        pass


if __name__ == "__main__":
    load_refs()
    LOG.info("persona adapter on :%d -> %s | voices: %s", PORT, POCKET, VOICE_REFS)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
