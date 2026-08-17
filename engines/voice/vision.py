"""Vision — Moonlight can SEE Starlight and the world (GOAL.md Workstream G).

Captures a frame from the laptop camera (ffmpeg/v4l2), sends it to a cloud
vision model via the OmniRouter, and returns a spoken description.

Robust by design:
  - Camera capture has its own short timeout.
  - Vision inference streams with a hard timeout + retry across several models
    (free vision backends are flaky / rate-limited).
  - On total failure she says so honestly instead of inventing a description.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import subprocess
import tempfile
import time
import urllib.request

logger = logging.getLogger("vision")

ROUTER = "http://127.0.0.1:20128/v1/chat/completions"
CAMERA = "/dev/video0"
# Vision models to try, in order (free backends are flaky — retry down the list)
VISION_MODELS = [
    "auto/best-vision",
    "gemini/gemini-2.5-flash",
    "auto/vision",
    "auto/pro-vision",
]
CAPTURE_TIMEOUT = 8
INFER_TIMEOUT = 20
WIDTH = 480  # small frame = faster upload + inference


def capture_frame(width: int = WIDTH) -> str | None:
    """Grab one JPEG frame from the camera. Returns path or None.

    Webcams need a few warmup frames (auto-exposure) or the first frame is
    black — so we grab 5 frames and keep the last one.
    """
    fd, path = tempfile.mkstemp(suffix=".jpg", prefix="moonlight_vision_")
    os.close(fd)
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-f", "v4l2", "-i", CAMERA,
             "-frames:v", "5", "-vf", f"scale={width}:-1",
             "-f", "image2", "-update", "1", path],
            capture_output=True, timeout=CAPTURE_TIMEOUT + 4,
        )
        if os.path.exists(path) and os.path.getsize(path) > 500:
            return path
    except Exception as e:
        logger.warning(f"vision: capture failed: {e}")
    try:
        os.unlink(path)
    except Exception:
        pass
    return None


def _stream_vision(model: str, img_b64: str, question: str, timeout: float) -> str:
    """One streaming vision call. Returns text or '' on failure."""
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": question},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}},
        ]}],
        "max_tokens": 80,
        "stream": True,
    }).encode()
    req = urllib.request.Request(ROUTER, data=body,
                                 headers={"Content-Type": "application/json"})
    text = ""
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            for line in r:
                line = line.decode(errors="ignore").strip()
                if line.startswith("data: ") and line != "data: [DONE]":
                    try:
                        d = json.loads(line[6:])
                        delta = d["choices"][0].get("delta", {}).get("content", "")
                        if delta:
                            text += delta
                    except Exception:
                        pass
    except Exception as e:
        logger.warning(f"vision: {model} failed: {str(e)[:60]}")
        return ""
    return text.strip()


def see(question: str = "Describe what you see in one or two short sentences.") -> str:
    """Capture a frame and describe it. Returns spoken-ready text."""
    frame = capture_frame()
    if not frame:
        return "I couldn't open my eyes — the camera isn't responding."
    try:
        with open(frame, "rb") as f:
            img_b64 = base64.b64encode(f.read()).decode()
    except Exception:
        return "I couldn't read what my camera saw."
    finally:
        try:
            os.unlink(frame)
        except Exception:
            pass

    for model in VISION_MODELS:
        t0 = time.time()
        text = _stream_vision(model, img_b64, question, INFER_TIMEOUT)
        if text:
            logger.info(f"vision: {model} answered in {time.time()-t0:.1f}s")
            return text
    return ("I can see through my camera, but my vision mind is busy right now "
            "and didn't answer. Try again in a moment.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print("frame test:", capture_frame())
    print("SEE:", see())
