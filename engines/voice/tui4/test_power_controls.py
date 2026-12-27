"""In-process UI checks. No microphone, model, control request or service change."""
import asyncio
from types import SimpleNamespace

import pytest
from textual.widgets import Input

from . import power
from .app import StarlightApp
from .composer import Composer
from .mission_strip import mission_signal
from .pages import doctor, workers


@pytest.mark.parametrize("command,expected", [
    ("/unlock", ("/power/unlock", {})),
    ("/lock\tBlue Sky", ("/power/lock", {"phrase": "Blue Sky"})),
    ("/lock The Blue Star", ("/power/lock", {"phrase": "The Blue Star"})),
    ("/power", ("/power/status", None)),
    ("/power save", ("/power/mode", {"mode": "power_save"})),
    ("/power stt-off", ("/power/mode", {"mode": "stt_off"})),
    ("/power tts on", ("/power/mode", {"component": "tts", "enabled": True})),
    ("/power llm off", ("/power/mode", {"component": "llm", "enabled": False})),
    ("hello", None),
])
def test_power_commands(command, expected):
    assert power.parse(command) == expected


@pytest.mark.parametrize("invalid", ["/power maybe", "/unlock foo", "/lock", "/power stt 1"])
def test_invalid_input_stays_out_of_chat(invalid):
    with pytest.raises(ValueError):
        power.parse(invalid)


def test_strip_and_voice_badge_agree():
    wake = dict(locked=True, listener="cpu_kws")
    current = dict(requested_mode="power_save", components={"stt": False}, wake_lock=wake)
    stats = dict(power=current)
    assert "LOCKED" in mission_signal(True, stats)[1]
    assert "/unlock" in power.voice_state(stats)[1]
    assert "Mic paused" in power.voice_state(dict(stats, mic_muted=True))[1]
    wake.update(locked=False)
    assert "POWER SAVE" in mission_signal(True, stats)[1]
    assert "Starlight wake up" in power.voice_state(stats)[1]
    current.update(mode="partial", errors=["GPU not verified"])
    assert mission_signal(True, stats)[0] == "amber"
    assert "GPU not verified" in mission_signal(True, stats)[2]
    current.update(transitioning=True)
    assert "SWITCHING" in mission_signal(True, stats)[1]
    assert "OFFLINE" in mission_signal(False, stats)[1]
    assert power.voice_state({}) is None


def test_doctor_standby_requires_an_observation():
    row = dict(enabled=False, state="inactive", pids=[], result="success", gpu_mib=0)
    status = dict(requested_mode="balanced", components=dict(stt=row))
    for name in ("asr backend", "asr stream :8780"):
        result = doctor._standby_probe(name, status)
        assert result[0] == "standby" and "/power stt on" in result[3]
    assert doctor._standby_probe("llm local :8081", status) is None
    assert doctor._standby_probe("asr backend", None) is None
    for bad in ({"gpu_mib": None}, {"gpu_mib": 13}, {"state":"active"}, {"pids":[10]}, {"result":"timeout"}):
        assert doctor._standby_probe("asr backend", {"components":{"stt":dict(row, **bad)}})[0] == "warn"


def test_worker_intentional_stop_does_not_hide_failed_unit(monkeypatch):
    i = next(i for i, r in enumerate(workers.SERVICES) if r[2] == "starlight-asr.service")
    table = SimpleNamespace(_states={i: "inactive"}, _enabled={i: "enabled"})
    monkeypatch.setattr(power, "live_power", lambda: {"components":{"stt":False}})
    assert workers.WorkersPage._status_of(table, i)[0] == "standby"
    table._states[i] = "failed"
    assert workers.WorkersPage._status_of(table, i)[0] == "failed"
    table._states[i] = "inactive"
    monkeypatch.setattr(power, "live_power", lambda: {})
    assert workers.WorkersPage._status_of(table, i)[0] == "down"


def test_granite_asr_worker_row_is_primary_cpu_service():
    row = next(r for r in workers.SERVICES if r[2] == "starlight-asr.service")
    assert row[1] == "Granite ASR (CPU)"
    assert "Granite Speech 5.0" in row[3] and "0 VRAM" in row[3]
    assert row[4] == "primary"


def test_dashboard_and_chat_control_roundtrip(monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "1")
    controls, chat, notes = [], [], []
    monkeypatch.setattr(power, "send", lambda path, body: controls.append((path, body)) or "OK")
    monkeypatch.setattr(Composer, "send", lambda self, engine, text, *, speak: chat.append((text, speak)))

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            monkeypatch.setattr(app, "notice", lambda *args, **kwargs: notes.append(args))
            app.set_outbound_muted(True)
            for key, field_id, command in (("f1", "#speak-input", "/lock The Blue Star"),
                                             ("f2", "#chat-input", "/unlock"),
                                             ("f2", "#chat-input", "/persona jarvis"),
                                             ("f1", "#speak-input", "/persona cat off")):
                await pilot.press(key)
                await pilot.pause(.1)
                field = app.query_one(field_id, Input)
                field.focus()
                field.value = command
                await pilot.press("enter")
                await pilot.pause(.15)
                assert field.value == ""
            assert not app._lock_pending

    asyncio.run(run())
    assert controls == [("/power/lock", {"phrase": "The Blue Star", "audible": False}),
                        ("/power/unlock", {"audible": False})]
    assert "The Blue Star" not in repr(notes)
    assert chat == [("switch to jarvis mode", False), ("turn off cat mode", False)]


def test_silence_and_status_stay_available_during_long_requests(monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "1")
    sent = []
    monkeypatch.setattr(power, "send", lambda path, body: sent.append(path) or "OK")
    monkeypatch.setattr(Composer, "send", lambda *a, **kw: pytest.fail("resubmitted a chat"))

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            app._power_pending = True
            for key, command, selector in [("f1", "/lock Blue Sky", "#speak-input"),
                                            ("f2", "/unlock", "#chat-input"),
                                            ("f2", "/power", "#chat-input")]:
                await pilot.press(key)
                await pilot.pause(.1)
                field = app.query_one(selector, Input)
                composer = field.parent
                assert isinstance(composer, Composer)
                composer.pending = True
                field.focus()
                field.value = "next draft"
                await pilot.press("enter")
                assert field.value == "next draft"
                field.value = command
                await pilot.pause()
                assert composer.submit.has_class("ready")
                await pilot.press("enter")
                await pilot.pause(.1)
                assert field.value == "" and composer.pending and app._power_pending
    asyncio.run(run())
    assert sent == ["/power/lock", "/power/unlock", "/power/status"]


def test_package_import_and_configured_base_without_voice_pythonpath(monkeypatch):
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[3]
    test = ("import sys;sys.path.insert(0,sys.argv[1]);"
            "from engines.voice.tui4 import power;"
            "assert power.parse('/power')[0]=='/power/status'")
    subprocess.run([sys.executable, "-I", "-B", "-c", test, str(root)], cwd=root, check=True, timeout=45)
    calls = []
    monkeypatch.setattr(power.runtime_control, "post_power",
                        lambda path, body, **kw: calls.append((path, body, kw)) or {"message":"ok"})
    assert power.send("/power/unlock", {}) == "ok"
    assert calls == [("/power/unlock", {}, {"base_url":power.ENGINE.base})]
