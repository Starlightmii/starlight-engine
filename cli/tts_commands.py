"""Explicit speech command using the saved TTS endpoint and observed outcomes."""
from __future__ import annotations

import http.client
import io
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import wave


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _configured_base():
    from engines.voice.tts_endpoints import get_tts_config
    return get_tts_config()["base_url"].rstrip("/")


def _post(opener, base, path, payload, limit):
    request = urllib.request.Request(base + path, data=json.dumps(payload).encode(),
                                    headers={"Content-Type": "application/json"}, method="POST")
    with opener.open(request, timeout=30) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("TTS response exceeded the command's output limit")
    return raw


def _play_wav(raw):
    try:
        with wave.open(io.BytesIO(raw), "rb") as wav:
            if wav.getnframes() <= 0:
                raise ValueError("empty audio")
    except (wave.Error, EOFError, ValueError):
        print("TTS did not return a valid nonempty WAV; nothing was played.", file=sys.stderr)
        return 1
    path = None
    try:
        with tempfile.NamedTemporaryFile(prefix="starlight-tts-say-", suffix=".wav", delete=False) as stream:
            path = stream.name
            stream.write(raw)
        player = subprocess.run(["paplay", path], capture_output=True, timeout=30)
        if player.returncode:
            print(f"Audio player failed with exit status {player.returncode}; playback was not confirmed.", file=sys.stderr)
            return 1
        print("Audio player completed playback.")
        return 0
    except subprocess.TimeoutExpired:
        print("Audio player timed out; playback outcome is uncertain. No request was repeated.", file=sys.stderr)
        return 4
    except OSError:
        print("Audio player could not start; playback was not confirmed.", file=sys.stderr)
        return 1
    finally:
        if path is not None:
            try:
                os.unlink(path)
            except OSError:
                pass


def say(voice, text):
    if not isinstance(voice, str) or not voice.strip() or not isinstance(text, str) or not text.strip():
        print("Usage: starlight tts-say <voice> <text>", file=sys.stderr)
        return 2
    try:
        base = _configured_base()
    except (OSError, ValueError, KeyError):
        print("The saved TTS endpoint could not be read. Check the TTS settings.", file=sys.stderr)
        return 1
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        try:
            raw = _post(opener, base, "/say", {"text": text, "voice": voice, "play": True, "file": False}, 65536)
        except urllib.error.HTTPError as error:
            error.close()
            if error.code not in (404, 405):
                raise
            # Only an explicit unsupported operation permits this alternative.
            raw = _post(opener, base, "/synthesize", {"text": text, "voice": voice, "format": "wav", "speed": 1.15}, 32 * 1024 * 1024)
            return _play_wav(raw)
        receipt = json.loads(raw)
        if not isinstance(receipt, dict):
            raise ValueError("invalid receipt")
        status = str(receipt.get("status", "")).lower()
        if receipt.get("error") or receipt.get("ok") is False or status in ("error", "failed", "failure", "rejected"):
            print("TTS rejected the playback request.", file=sys.stderr)
            return 1
        if receipt.get("queued") is False or (receipt.get("played") is False and receipt.get("queued") is not True):
            print("TTS returned audio, but did not confirm queued or started playback.", file=sys.stderr)
            return 3
        if receipt.get("ok") is True or status in ("ok", "queued", "playing", "complete", "completed", "done", "success"):
            print("Configured TTS accepted the playback request.")
            return 0
        print("TTS responded, but did not confirm the playback request.", file=sys.stderr)
        return 3
    except urllib.error.HTTPError as error:
        error.close()
        print(f"TTS returned HTTP {error.code}; playback was not confirmed. No request was repeated.", file=sys.stderr)
        return 1
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError):
        print("TTS response was lost or invalid; playback outcome is uncertain. No request was repeated.", file=sys.stderr)
        return 4
