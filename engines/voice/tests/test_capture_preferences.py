"""Microphone preferences and resource ownership, with all hardware mocked."""
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
from types import SimpleNamespace

import pytest

import atomic_preferences as A
import mic_capture as M


@pytest.fixture
def prefs(tmp_path, monkeypatch):
    target = tmp_path / "state" / "mic-device.json"
    monkeypatch.setattr(M, "MIC_PREF_PATH", str(target))
    monkeypatch.setattr(M, "_DEFAULT_MIC_PREF_PATH", str(target), raising=False)
    monkeypatch.setattr(M, "_LEGACY_MIC_PREF_PATH", str(tmp_path / "legacy.json"), raising=False)
    monkeypatch.setattr(M, "_MIC_PREF_EXPLICIT", False, raising=False)
    def hardware(*args, **kwargs):
        pytest.fail("Preference operation unexpectedly queried audio hardware")
    monkeypatch.setattr(M.sd, "query_devices", hardware)
    return target


def capture():
    value = M.AudioCapture()
    value._device_cache = [
        {"idx": 0, "name": "Analog fixture", "kind": "analog", "rate": 16000, "channels": 1},
        {"idx": 1, "name": "USB fixture", "kind": "other", "rate": 48000, "channels": 1},
        {"idx": 2, "name": "Monitor fixture", "kind": "monitor", "rate": 48000, "channels": 2},
    ]
    return value


def test_default_choice_saves_without_touching_hardware_or_live_capture(prefs):
    value = capture()
    value.running = True
    result = value.set_device("default")
    assert result["status"] == "ok" and result["device"] == "default"
    assert value._device_label == "analog"  # applies on the existing clean restart
    assert value.load_pref() == "default"
    assert stat.S_IMODE(prefs.stat().st_mode) == 0o600


@pytest.mark.parametrize("bad", [True, False, 1.0, -1, {}, [], None])
def test_invalid_index_types_cannot_select_a_real_microphone(prefs, bad):
    value = capture()
    result = value.set_device(bad)
    assert result["status"] == "error"
    assert not prefs.exists()


def test_monitor_index_cannot_be_selected_as_microphone(prefs):
    assert capture().set_device(2)["status"] == "error"
    assert not prefs.exists()


def test_failed_atomic_save_preserves_previous_selection(prefs, monkeypatch):
    value = capture()
    assert value.set_device("analog")["status"] == "ok"
    previous = prefs.read_bytes()
    def fail(*args, **kwargs):
        raise OSError("simulated full disk")
    monkeypatch.setattr(A.os, "replace", fail)
    result = value.set_device("default")
    assert result["status"] == "error"
    assert prefs.read_bytes() == previous
    assert value.load_pref() == "analog"


def test_legacy_fallback_is_read_only_and_new_choice_wins(prefs):
    legacy = Path(M._LEGACY_MIC_PREF_PATH)
    legacy.write_text('{"device":"analog"}')
    before = legacy.read_bytes()
    assert M.AudioCapture.load_pref() == "analog"
    assert not prefs.exists()
    assert capture().set_device("default")["status"] == "ok"
    assert M.AudioCapture.load_pref() == "default"
    assert legacy.read_bytes() == before


def test_explicit_path_does_not_read_legacy_fallback(prefs, monkeypatch):
    Path(M._LEGACY_MIC_PREF_PATH).write_text('{"device":"analog"}')
    monkeypatch.setattr(M, "_MIC_PREF_EXPLICIT", True, raising=False)
    assert M.AudioCapture.load_pref() is None


def test_default_preference_path_is_durable_xdg_and_override_is_respected(tmp_path, monkeypatch):
    source = Path(M.__file__)
    def isolated(name):
        spec = importlib.util.spec_from_file_location(name, source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state-root"))
    monkeypatch.delenv("STARLIGHT_MIC_PREF", raising=False)
    assert isolated("_capture_xdg_pref").MIC_PREF_PATH == str(tmp_path / "state-root/starlight/mic-device.json")
    custom = tmp_path / "explicit.json"
    monkeypatch.setenv("STARLIGHT_MIC_PREF", str(custom))
    assert isolated("_capture_explicit_pref").MIC_PREF_PATH == str(custom)


def test_default_is_resolved_on_start_not_replaced_by_analog(prefs, monkeypatch):
    value = capture()
    monkeypatch.setattr(value, "load_pref", lambda: "default")
    monkeypatch.setattr(value, "_enumerate", lambda: list(value._device_cache))
    monkeypatch.setattr(M.sd, "query_devices", lambda *a, **k: {
        "name": "System default fixture", "default_samplerate": 48000,
        "max_input_channels": 1})
    observed = []
    monkeypatch.setattr(value, "_open_stream", lambda: observed.append(
        (value.device, value._device_label, value.native_rate)))
    value.start()
    assert observed == [(None, "default", 48000)]


def test_system_default_is_preferred_over_an_unrelated_bluetooth_source(monkeypatch):
    analog = SimpleNamespace(id="analog-fixture", name="Analog", ismonitor=False)
    bluetooth = SimpleNamespace(id="bluez-fixture", name="Headset", ismonitor=False)
    chosen = SimpleNamespace(id="usb-fixture", name="USB default", ismonitor=False)
    monkeypatch.setitem(sys.modules, "soundcard", SimpleNamespace(
        all_microphones=lambda: [analog, bluetooth, chosen],
        default_microphone=lambda: chosen))
    value = capture()
    value._device_label = "default"
    value._device_kind = "default"
    value._device_name = ""
    assert value._find_soundcard_mic() is chosen


def test_monitor_default_is_never_used_as_a_voice_microphone(monkeypatch):
    monitor = SimpleNamespace(id="speaker.monitor", name="Monitor", ismonitor=True)
    monkeypatch.setitem(sys.modules, "soundcard", SimpleNamespace(
        all_microphones=lambda: [monitor],
        default_microphone=lambda: monitor))
    value = capture()
    value._device_label = "default"
    value._device_kind = "default"
    assert value._find_soundcard_mic() is None


def test_capture_close_and_route_cleanup_still_run_when_stop_raises():
    calls = []
    def stop():
        calls.append("stop")
        raise OSError("synthetic stop failure")
    value = capture()
    value.stream = SimpleNamespace(stop=stop, close=lambda: calls.append("close"))
    value._native_route = SimpleNamespace(close=lambda: calls.append("route"))
    value.running = True
    value.stop()
    assert calls == ["stop", "close", "route"]
    assert value.stream is None and value._native_route is None and value.running is False


def test_soundcard_warmup_failure_releases_entered_recorder(monkeypatch):
    calls = []
    class Recorder:
        def __enter__(self):
            calls.append("enter")
            return self
        def record(self, **kwargs):
            raise RuntimeError("synthetic warmup failure")
        def __exit__(self, *args):
            calls.append("exit")
    monkeypatch.setitem(sys.modules, "soundcard", SimpleNamespace())
    mic = SimpleNamespace(recorder=lambda **kwargs: Recorder())
    with pytest.raises(RuntimeError, match="warmup"):
        M._SoundcardStream(mic, 16000, 1)
    assert calls == ["enter", "exit"]


@pytest.mark.parametrize("level,expected,warning", [
    (0.0, "No usable input", True),
    (0.00001, "No usable input", True),
    (0.00034, "Quiet input", False),
    (0.015, "mic health OK", False),
])
def test_capture_startup_distinguishes_quiet_from_zero_pcm(prefs, caplog, level, expected, warning):
    import logging
    import numpy as np
    stream = SimpleNamespace(read=lambda n: (np.full(n, level, dtype=np.float32), False))
    value = M.AudioCapture(chunk_ms=80)
    value.stream = stream
    value.native_rate = 16000
    with caplog.at_level(logging.INFO, logger=M.logger.name):
        for _ in range(75):
            pcm, _ = value.read_chunk()
    assert not np.any(pcm) if warning else np.any(pcm)
    records = [r for r in caplog.records if expected in r.getMessage()]
    assert len(records) == 1
    assert (records[0].levelno == logging.WARNING) == warning
    assert "APPEARS DEAD" not in caplog.text
