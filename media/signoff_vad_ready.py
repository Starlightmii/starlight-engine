#!/usr/bin/env python3
"""Generate Moonlight TTS (Qiqi voice) sign-off MP3/WAV.

Run after the session work is complete:
  /opt/starlight-venvs/moonlight-v2/bin/python3 \\
    media/signoff_vad_ready.py

Calls GPT-SoVITS :9880 /synthesize → saves WAV (converts to MP3 if ffmpeg present).
"""
import json
import os
import sys
import urllib.request

TTS_URL = "http://127.0.0.1:9880/synthesize"
VOICE = "qiqi"  # Moonlight's primary voice (FP16)

# Qiqi's sign-off: short, warm, in-character
TEXT = (
    "FireRedVAD gate is ready, Starlight. "
    "The omnivad package, the tests, the telemetry — all written. "
    "Just install omnivad in the moonlight venv and we'll silence "
    "those false triggers for good. I'll keep the gate warm until you're ready."
)

OUT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "media",
)
os.makedirs(OUT_DIR, exist_ok=True)

WAV_PATH = os.path.join(OUT_DIR, "signoff_vad_ready.wav")
MP3_PATH = os.path.join(OUT_DIR, "signoff_vad_ready.mp3")


def synthesize(text: str, voice: str) -> bytes:
    """POST to GPT-SoVITS /synthesize, return raw WAV bytes."""
    payload = json.dumps({"text": text, "voice": voice}).encode()
    req = urllib.request.Request(
        TTS_URL, data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def wav_to_mp3(wav_path: str, mp3_path: str) -> bool:
    """Convert WAV → MP3 via ffmpeg if available."""
    import shutil
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    ret = os.system(
        f'{ffmpeg} -y -i "{wav_path}" -codec:a libmp3lame -qscale:a 2 "{mp3_path}"'
    )
    return ret == 0 and os.path.isfile(mp3_path)


def main():
    try:
        wav_data = synthesize(TEXT, VOICE)
    except Exception as e:
        print(f"✗ TTS :9880 unreachable: {e}", file=sys.stderr)
        print("  Ensure moonlight-tts.service is running:", file=sys.stderr)
        print("  systemctl --user start moonlight-tts", file=sys.stderr)
        sys.exit(1)

    with open(WAV_PATH, "wb") as f:
        f.write(wav_data)

    # Try MP3 conversion
    if wav_to_mp3(WAV_PATH, MP3_PATH):
        print(f"✓ WAV + MP3 written: {MP3_PATH}")
    else:
        print(f"✓ WAV written (no ffmpeg for MP3): {WAV_PATH}")

    print(f"  {len(wav_data)} bytes, voice={VOICE}, text_len={len(TEXT)} chars")


if __name__ == "__main__":
    main()
