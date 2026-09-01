"""TTS kill-switch fast-path: when /tmp/starlight_tts_mode says 'off', tts_speak
routes to Pocket IMMEDIATELY (no 3x retry dead-wait against :9880)."""
import json
from unittest import mock

import voice_loop


def _mode_file(tmp_path, content):
    p = tmp_path / "mode"
    voice_loop.TTS_MODE_FILE = str(p)
    if content is not None:
        p.write_text(content)


def test_tts_off_routes_straight_to_pocket(tmp_path, monkeypatch):
    monkeypatch.setattr(voice_loop, "TTS_MODE_FILE", str(tmp_path / "mode"))
    (tmp_path / "mode").write_text("off")
    calls = []

    def fake_pocket(text, voice):
        calls.append(("pocket", voice))
        return {"status": "ok", "voice": voice, "engine": "pocket_fallback"}

    # make :9880 look healthy so the ONLY way Pocket is chosen is the mode file
    def healthy_health():
        class R:
            def read(self): return b'{"status":"ok"}'
            def __enter__(self): return self
            def __exit__(self, *a): pass
        return R()

    def failing_urlopen(req, timeout=30):
        calls.append(("urlopen",))  # any :9880 traffic in off mode = fail
        raise AssertionError("must not call :9880 in off mode")

    with mock.patch.object(voice_loop, "_pocket_emergency", side_effect=fake_pocket), \
         mock.patch.object(voice_loop.urllib.request, "urlopen", side_effect=failing_urlopen):
        r = voice_loop.tts_speak("hello", "qiqi")
    assert r["engine"] == "pocket_fallback"
    assert calls == [("pocket", "qiqi")]


def test_tts_on_keeps_primary_path(tmp_path, monkeypatch):
    monkeypatch.setattr(voice_loop, "TTS_MODE_FILE", str(tmp_path / "mode"))
    (tmp_path / "mode").write_text("on")
    calls = []
    # patch urlopen at the module the real _post uses
    def fake_urlopen(req, timeout=30):
        calls.append(("urlopen",))
        class R:
            def read(self): return json.dumps({"status": "ok", "synth_time_s": 1.0}).encode()
            def __enter__(self): return self
            def __exit__(self, *a): pass
        return R()

    def failing_pocket(text, voice):
        calls.append(("pocket",))
        return {"status": "error"}

    with mock.patch.object(voice_loop.urllib.request, "urlopen", side_effect=fake_urlopen), \
         mock.patch.object(voice_loop, "_pocket_emergency", side_effect=failing_pocket):
        r = voice_loop.tts_speak("hello", "qiqi")
    assert r.get("synth_time_s") == 1.0
    assert calls == [("urlopen",)], f"unexpected calls: {calls}"


def test_no_mode_file_keeps_primary_path(tmp_path, monkeypatch):
    monkeypatch.setattr(voice_loop, "TTS_MODE_FILE", str(tmp_path / "nonexistent"))
    calls = []

    def fake_urlopen(req, timeout=30):
        calls.append(("urlopen",))
        class R:
            def read(self): return json.dumps({"status": "ok", "synth_time_s": 1.0}).encode()
            def __enter__(self): return self
            def __exit__(self, *a): pass
        return R()

    with mock.patch.object(voice_loop.urllib.request, "urlopen", side_effect=fake_urlopen):
        r = voice_loop.tts_speak("hello", "qiqi")
    assert r.get("synth_time_s") == 1.0
    assert calls == [("urlopen",)]
