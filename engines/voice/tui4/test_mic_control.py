"""In-memory dashboard → authenticated voice handler → fenced microphone lease."""
import asyncio
from datetime import datetime, timedelta, timezone
from email.message import Message
import importlib.util
import io
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import urllib.error

import pytest

from .. import runtime_control
from . import engine
from .app import StarlightApp
from .store import STORE, Store


@pytest.fixture
def control(monkeypatch, tmp_path):
    """Drive both real request handlers without a listener, mic or saved user state."""
    for key in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    source = Path(__file__).resolve().parents[1] / "main.py"
    spec = importlib.util.spec_from_file_location("_mute_service_fixture", source)
    service = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, service)
    spec.loader.exec_module(service)
    from runtime_telemetry import stamp
    import runtime_settings
    monkeypatch.setattr(runtime_settings, "persist_updates",
                        lambda *_: pytest.fail("A mic lease is not a preference"))
    service._mic_lease_watchdog = lambda: None
    service.log_event = lambda *_: None
    service.PIPELINE = SimpleNamespace(stats=lambda: {
        "mic_muted": service.CONFIG["mic_muted"],
        "mic_muted_owner": service.CONFIG["mic_muted_owner"],
        "capture": {"running": True, "rms": .025}, "telemetry": stamp(),
    })
    service._PIPELINE = None

    class Local:
        def __init__(self):
            self.calls = []
            self.service = service
            self.lose_write = False

        def open(self, req, timeout):
            path = req.selector
            self.calls.append((req.get_method(), path))
            if path == "/permissions":
                service._CONTROL_TOKEN = "synthetic-" + str(len(self.calls))
            handler = service.DebugHandler.__new__(service.DebugHandler)
            handler.path = path
            handler.client_address = ("127.0.0.1", 8760)
            handler.headers = headers = Message()
            headers["Host"] = req.host
            for name, value in req.header_items():
                headers[name] = value
            headers["Content-Length"] = str(len(req.data or b""))
            handler.rfile = io.BytesIO(req.data or b"")
            responses = []
            handler._send_json = lambda code, result: responses.append((code, result))
            getattr(handler, "do_" + req.get_method())()
            code, result = responses[0]
            if self.lose_write and path == "/config":
                raise TimeoutError("Reply lost after applying the action")
            response = io.BytesIO(json.dumps(result).encode())
            if code != 200:
                raise urllib.error.HTTPError(req.full_url, code, "local rejection", {}, response)
            return response

    local = Local()
    monkeypatch.setattr(runtime_control, "_opener", lambda: local)
    return local


def test_fresh_authorization_for_acquire_renew_release(control):
    import urllib.request
    mute = {"mic_muted": True, "owner": "tui4"}
    # The old raw request is rejected by the real service before touching capture.
    raw = urllib.request.Request(engine.BASE + "/config", data=json.dumps(mute).encode(),
                                 headers={"Content-Type":"application/json"})
    with pytest.raises(urllib.error.HTTPError) as error:
        control.open(raw, 1)
    assert error.value.code == 403
    assert control.service.MIC_LEASE.owner() is None
    control.calls.clear()
    engine._post("/config", mute)
    lease = control.service.MIC_LEASE
    token = lease.token
    assert lease.owner() == "tui4"
    engine._post("/config", mute)
    assert lease.owner() == "tui4" and lease.token == token
    engine._post("/config", {**mute, "mic_muted": False})
    assert lease.owner() is None
    assert control.calls == [("GET", "/permissions"), ("POST", "/config")]*3


def test_stale_release_cannot_confirm_or_unmute_another_owner(control):
    engine._post("/config", {"mic_muted": True, "owner": "tui4"})
    engine._post("/config", {"mic_muted": True, "owner": "tui4:stt"})
    with pytest.raises(runtime_control.ControlError):
        engine._post("/config", {"mic_muted": False, "owner": "tui4"})
    assert control.service.MIC_LEASE.owner() == "tui4:stt"
    assert control.service.CONFIG["mic_muted"] is True


@pytest.mark.parametrize("lost", [True, False])
def test_press_m_verifies_live_state_even_with_lost_reply(control, monkeypatch, lost):
    control.lose_write = lost
    monkeypatch.setenv("TUI4_FROZEN", "1")
    monkeypatch.setattr(STORE, "_m", {})

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(116, 36)) as pilot:
            await pilot.pause(.2)
            monkeypatch.setenv("TUI4_FROZEN", "0")
            STORE._set("core_up", True, "fixture")
            for muted in (True, False):
                await pilot.press("m")
                for _ in range(60):
                    await pilot.pause(.025)
                    if not app._mic_push_active:
                        break
                assert not app._mic_push_active and not app._mic_lease_error
                assert app._mic_muted is muted
                assert STORE.get("stats")["mic_muted"] is muted
                assert STORE.get("stats")["capture"]["running"] is True
                assert ("muted for voice input" if muted else "Capture is running") in app._speak_msg
                assert app.query_one("#orb").signal.phase == ("Mic paused" if muted else "Listening")
            assert control.calls == [("GET","/permissions"), ("POST","/config"), ("GET","/stats")]*2
            monkeypatch.setenv("TUI4_FROZEN", "1")

    asyncio.run(run())


def test_delayed_or_stale_readback_does_not_change_capture(monkeypatch):
    cache = Store()
    now = datetime.now(timezone.utc)
    def observed(seq, age=0):
        return {"capture":{"running":True}, "mic_muted":True, "mic_muted_owner":"tui4",
                "telemetry":{"instance_id":"runtime", "sequence":seq,
                             "generated_at":(now-timedelta(seconds=age)).isoformat()}}
    cache._set("stats", observed(5), "fixture")
    saved = cache.metric("stats")
    for value in [observed(4), observed(5), observed(6, 45), {"mic_muted":False},
                  {**observed(6), "mic_muted_owner":None}, {**observed(6), "capture":"bad"},
                  {"telemetry": ["broken"]}, None]:
        monkeypatch.setattr(engine.ENGINE, "capture_status", lambda: value)
        assert cache.refresh_capture() is None
        assert cache.metric("stats") == saved


def test_manual_mute_survives_asr_lab_without_listening_gap(control, monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "0")
    monkeypatch.setattr(STORE, "_m", {})
    app = StarlightApp(no_login=True)
    engine._post("/config", {"mic_muted": True, "owner": "tui4"})
    app._mic_muted = True
    app._tick_n = 1

    def wait_for(predicate):
        for _ in range(100):
            if predicate():
                return
            time.sleep(.01)
        pytest.fail("Mic transfer timed out")

    try:
        app._panel_mic("stt", bench=True)
        wait_for(lambda: control.service.CONFIG["mic_muted_owner"] == "tui4:stt")
        assert STORE.refresh_capture()["mic_muted_owner"] == "tui4:stt"
        app._panel_mic("dash")
        wait_for(lambda: not app._mic_panel_pending)
        app._sync_mic_lease()  # the last cached observation still belongs to F8
        assert app._mic_muted and control.service.CONFIG["mic_muted_owner"] == "tui4"
        assert control.calls.count(("POST", "/config")) == 3
    finally:
        if app._mic_lease_stop is not None:
            app._mic_lease_stop.set()


def test_unknown_write_reconciles_only_from_newer_poll(control, monkeypatch):
    monkeypatch.setattr(STORE, "_m", {})
    app = StarlightApp(no_login=True)
    monkeypatch.setattr(app, "flash", lambda msg: None)
    monkeypatch.setattr(app, "_push_mic_mute", lambda **kw: pytest.fail("unexpected replay"))
    app._tick_n = 5
    assert STORE.refresh_capture()["mic_muted"] is False
    engine._post("/config", {"mic_muted": True, "owner": "tui4"})
    app._finish_mic_mute(True, False, True)
    app._sync_mic_lease()
    assert app._mic_lease_error and not app._mic_muted
    STORE.refresh_capture()
    app._sync_mic_lease()
    assert app._mic_muted and not app._mic_lease_error
    engine._post("/config", {"mic_muted": True, "owner": "other"})
    STORE.refresh_capture()
    app._sync_mic_lease()
    assert not app._mic_muted
    app.action_mute_mic()
    assert control.service.MIC_LEASE.owner() == "other"
    assert control.calls.count(("POST", "/config")) == 2


@pytest.mark.parametrize("running,enabled,expected", [
    (False, True, "capture stopped"),
    (True, False, "voice input is disabled"),
    (True, True, "Capture is running"),
])
def test_mic_release_reports_capture_separately(monkeypatch, running, enabled, expected):
    app = StarlightApp(no_login=True)
    messages = []
    monkeypatch.setattr(app, "flash", messages.append)
    app._finish_mic_mute(False, True, True, {
        "mic_muted": False, "mic_muted_owner": None, "voice_loop_enabled": enabled,
        "capture": {"running": running},
    })
    assert not app._mic_muted and expected in messages[-1]
