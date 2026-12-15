"""Regression tests for the dashboard event-flow fixes (2026-10-18).

Covers:
  * the TTS engine label the dashboard renders actually names the live engine
  * a client disconnecting mid-response cannot raise out of the handler
"""
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

HAVE_TUI = True
try:  # textual is needed to import main.py
    import textual  # noqa: F401
except Exception:  # noqa: BLE001
    HAVE_TUI = False


@unittest.skipUnless(HAVE_TUI, "textual not installed")
class TestBrokenPipeHardening(unittest.TestCase):
    """_safe_write must swallow client disconnects, not propagate them."""

    class _Handler:
        def __init__(self, exc):
            self.exc = exc
            self.wfile = io.BytesIO()

        def _safe_write(self, data):
            from main import DebugHandler
            return DebugHandler._safe_write(self, data)

    def _broken(self, exc):
        h = self._Handler(exc)
        h.wfile = io.BytesIO()
        # make write raise the disconnect error
        def boom(_b):
            raise exc
        h.wfile = type("W", (), {"write": staticmethod(boom)})()
        return h._safe_write(b"x")

    def test_broken_pipe_returns_false(self):
        self.assertIs(self._broken(BrokenPipeError("client gone")), False)

    def test_connection_reset_returns_false(self):
        self.assertIs(self._broken(ConnectionResetError("reset")), False)

    def test_connection_aborted_returns_false(self):
        self.assertIs(self._broken(ConnectionAbortedError("aborted")), False)

    def test_os_error_returns_false(self):
        self.assertIs(self._broken(OSError("socket gone")), False)

    def test_real_write_returns_true(self):
        h = self._Handler(None)
        h.wfile = io.BytesIO()
        self.assertIs(h._safe_write(b"hello"), True)


class TestTTSEngineLabel(unittest.TestCase):
    """The dashboard renders voice_loop.TTS_ENGINE verbatim."""

    def _load(self):
        import voice_loop
        return voice_loop

    def test_default_label_matches_active_engine(self):
        vl = self._load()
        self.assertIn(vl.TTS_ENGINE, ("gsv_lite", "pocket"))

    def test_config_normalisation_keeps_legacy_aliases(self):
        import runtime_apply
        import runtime_settings
        from unittest.mock import patch
        vl = self._load()
        with patch.object(vl, "TTS_ENGINE", "pocket"):
            for alias in ("gpt-sovits", "gpt_sovits", "sovits"):
                config = {}
                body = runtime_settings.validate_updates({"tts_engine": alias})
                changed = runtime_apply.apply(body, config=config, pipeline=None, mic_update=None)
                self.assertEqual(changed["tts_engine"], "gsv_lite")
                self.assertEqual(config["tts_engine"], "gsv_lite")
                self.assertEqual(vl.TTS_ENGINE, "gsv_lite")

    def test_live_engine_is_not_labelled_gpt_sovits(self):
        vl = self._load()
        self.assertNotEqual(vl.TTS_ENGINE, "gpt-sovits",
                            "dashboard would display the stopped legacy engine")


if __name__ == "__main__":
    unittest.main()