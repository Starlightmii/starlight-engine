#!/usr/bin/env python3
"""Synthesize per-persona English backchannels (ChatGPT-style engagement).

Saves short ack WAVs under ~/.hermes/moonlight-tts/backchannels_en/<voice>/.
Uses the TTS server /say with play=false, file=true so nothing is spoken aloud.
"""
import json, os, time, urllib.request, sys

TTS = "http://127.0.0.1:9880"
OUT = os.path.expanduser("~/.hermes/moonlight-tts/backchannels_en")

# Short, natural engagement tokens per persona.
PHRASES = {
    "qiqi": ["Mm-hmm.", "Yeah.", "Right.", "I see.", "Uh-huh."],
    "mi":   ["Mm-hmm.", "Yeah.", "Uh-huh.", "Go on.", "Mm."],
}

def post(path, payload, timeout=120):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(f"{TTS}{path}", data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())

def main():
    os.makedirs(OUT, exist_ok=True)
    # Warm both voices.
    for voice in PHRASES:
        try:
            post("/preload", {"voice": voice}, timeout=120)
        except Exception as e:
            print(f"preload {voice}: {e}")
    for voice, phrases in PHRASES.items():
        vdir = os.path.join(OUT, voice)
        os.makedirs(vdir, exist_ok=True)
        for i, text in enumerate(phrases):
            slug = text.strip(". ").lower().replace("-", "").replace(" ", "_")
            dest = os.path.join(vdir, f"{i:02d}_{slug}.wav")
            if os.path.exists(dest) and os.path.getsize(dest) > 1000:
                print(f"skip {voice}/{slug} (exists)")
                continue
            try:
                r = post("/say", {"text": text, "voice": voice,
                                  "play": False, "file": True}, timeout=120)
                src = r.get("file")
                if src and os.path.exists(src):
                    os.replace(src, dest)
                    print(f"ok {voice}/{slug} ({r.get('synth_time_s')}s)")
                else:
                    print(f"FAIL {voice}/{slug}: {r}")
            except Exception as e:
                print(f"ERR {voice}/{slug}: {e}")
            time.sleep(0.2)
    print("DONE")

if __name__ == "__main__":
    main()
