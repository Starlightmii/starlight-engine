"""Speak one requested development update locally; do not start a chat turn."""
import argparse
import json
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

def request(port, path, data=None, timeout=5):
    req = Request(f"http://127.0.0.1:{port}{path}",
                  data=None if data is None else json.dumps(data).encode(),
                  headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=timeout) as r:
        return json.load(r)

def announce(text, voice):
    if request(9880, "/playing").get("playing"):
        return {"status": "busy", "reason": "audio already playing"}
    try:
        request(8760, "/tts/playing", {"playing": True, "listen": False, "only_if_idle": True})
    except HTTPError as e:
        if e.code == 409:
            return {"status": "busy", "reason": "conversation active"}
        raise
    try:
        result = request(9880, "/say", {"text": text, "voice": voice, "play": True, "file": False}, timeout=30)
        if not result.get("played"):
            return result
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                if not request(9880, "/playing", timeout=3).get("playing"):
                    return result
            except (OSError, URLError):
                # A slow health response is not proof that audio stopped.
                pass
            time.sleep(.2)
        raise TimeoutError("playback completion could not be verified")
    finally:
        # On failure, do not re-arm capture while audio is still playing.
        try:
            if not request(9880, "/playing").get("playing"):
                request(8760, "/tts/playing", {"playing": False})
        except Exception:
            pass

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("text")
    parser.add_argument("--voice", choices=["moonlight", "zero_two"], default="moonlight")
    args = parser.parse_args()
    print(json.dumps(announce(args.text, args.voice)))
