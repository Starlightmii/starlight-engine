"""tts_wait_done() resilience tests (2026-10-18).

Live failure these lock down: the Lite TTS server had NO /playing route, so
every poll raised HTTPError 404. The broad `except Exception` swallowed it and
slept 0.2s until the FULL timeout, holding barge_in.is_playing=True (which
suppresses every wake trigger) for 60-68 seconds per reply. The live journal
showed dozens of `GET /playing 404` per second during that window.

Fix: when /playing is 404, fall back to /health's playback snapshot; only
when both are unusable does the fail-safe wait remain.
"""
import io
import json
import os
import sys
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import voice_loop  # noqa: E402


class _Resp:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _http404(url):
    return urllib.error.HTTPError(url, 404, "Not Found", None, io.BytesIO(b""))


class TestMissingPlayingEndpoint(unittest.TestCase):
    def test_404_falls_back_to_health_and_returns_promptly(self):
        seen = []

        def fake_urlopen(req, timeout=0):
            url = getattr(req, "full_url", str(req))
            seen.append(url.rsplit("/", 1)[-1])
            if url.endswith("/playing"):
                raise _http404(url)
            if url.endswith("/health"):
                return _Resp({"playback": {"busy": False, "pending": {}}})
            raise AssertionError(f"unexpected url {url}")

        t0 = time.time()
        with mock.patch.object(urllib.request, "urlopen", fake_urlopen):
            ok = voice_loop.tts_wait_done(timeout=10)
        dt = time.time() - t0
        self.assertTrue(ok, "idle /health playback must end the wait")
        self.assertLess(dt, 3.0,
                        "must not burn the timeout once /health answers")
        self.assertIn("playing", seen, "should try /playing first")
        self.assertIn("health", seen, "should fall back to /health")

    def test_health_busy_keeps_waiting_until_idle(self):
        state = {"busy": True}

        def fake_urlopen(req, timeout=0):
            url = getattr(req, "full_url", str(req))
            if url.endswith("/playing"):
                raise _http404(url)
            return _Resp({"playback": {"busy": state["busy"], "pending": {}}})

        def flip():
            time.sleep(0.3)
            state["busy"] = False

        import threading
        threading.Thread(target=flip, daemon=True).start()
        with mock.patch.object(urllib.request, "urlopen", fake_urlopen):
            ok = voice_loop.tts_wait_done(timeout=5)
        self.assertTrue(ok)

    def test_health_busy_until_deadline_returns_false(self):
        def fake_urlopen(req, timeout=0):
            url = getattr(req, "full_url", str(req))
            if url.endswith("/playing"):
                raise _http404(url)
            return _Resp({"playback": {"busy": True, "pending": {}}})

        t0 = time.time()
        with mock.patch.object(urllib.request, "urlopen", fake_urlopen):
            ok = voice_loop.tts_wait_done(timeout=0.6)
        dt = time.time() - t0
        self.assertFalse(ok, "still-busy playback must time out as before")
        self.assertLess(dt, 3.0)


class TestPlayingEndpointHealthy(unittest.TestCase):
    def test_playing_true_then_false(self):
        seq = [{"playing": True, "remaining_s": 0.01},
               {"playing": True, "remaining_s": 0.01},
               {"playing": False, "remaining_s": 0.0}]

        def fake_urlopen(req, timeout=0):
            return _Resp(seq.pop(0) if len(seq) > 1 else seq[0])

        with mock.patch.object(urllib.request, "urlopen", fake_urlopen):
            t0 = time.time()
            ok = voice_loop.tts_wait_done(timeout=5)
        self.assertTrue(ok)
        self.assertLess(time.time() - t0, 3.0)


if __name__ == "__main__":
    unittest.main()
