"""Provider UI uses explicit saved settings, masked keys and truthful acknowledgements."""
import asyncio
import copy
import io
import json
import urllib.error

import pytest
from textual.app import App
from textual.widgets import Button, Checkbox, Input, Select, Static

from . import provider_settings as P
from .pages import settings as S


def snapshot():
    return {
        "mode": "local",
        "config": {"router_url": "https://gateway.example/v1", "local_url": "http://127.0.0.1:8081/v1",
                   "cloud_model": "cloud-original", "local_model": "auto"},
        "active": {"provider": "local", "model": "detected-local", "state": "configured"},
        "providers": {
            "local": {"base_url": "http://127.0.0.1:8081/v1", "model": "auto", "key_configured": False,
                      "state": "configured", "last_test": None},
            "cloud": {"base_url": "https://gateway.example/v1", "model": "cloud-original", "key_configured": True,
                      "state": "configured", "last_test": None},
        },
    }


def test_status_distinguishes_saved_route_test_and_secret():
    data = snapshot()
    data["api_key"] = "never-return-raw-key"
    data["providers"]["cloud"]["api_key"] = "never-return-raw-key"
    text = P.status_text(data)
    assert "Requested mode: Local" in text
    assert "Effective route (next turn): local" in text
    assert "Not tested" in text and "Test passed" not in text
    assert "never-return" not in text
    assert P.provider_values(data)["provider_key"] == "Configured"
    data["mode"] = "both"
    assert P.provider_values(data)["llm_mode"] == "Cloud → local fallback"
    data["providers"]["cloud"]["last_test"] = {"ok": False, "error": "HTTP 401", "checked_at": 1000}
    assert "Test failed" in P.status_text(data)
    assert "HTTP 401" in P.status_text(data)


@pytest.mark.parametrize("result", [
    {}, {"changed": {}}, {"ok": False, "changed": {"voice_loop": False}},
    {"ok": True, "changed": {"llm_error": "bad model", "voice_loop": False}},
    {"status": "partial", "changed": {"voice_loop": False}},
    {"error": "not saved", "changed": {"voice_loop": False}},
    {"ok": True, "persisted": False, "changed": {"voice_loop": False}},
    {"changed": {"chat_speak": False}}, {"changed": {"voice_loop": True}},
])
def test_config_ack_rejects_http_success_without_applied_setting(result):
    assert not S._config_ack({"voice_loop": False}, result)


@pytest.mark.parametrize(("payload", "changed"), [
    ({"voice_loop": False}, {"voice_loop": False}),
    ({"vad": {"enabled": False}}, {"vad.enabled": False}),
    ({"vad": {"enabled": False}}, {"vad": {"enabled": False}}),
    ({"asr_vad_gate": False}, {"asr_stream": {"vad_gate": False}}),
    ({"llm_cloud_model": "next"}, {"llm": {"cloud_model": "next"}}),
    ({"wake_words": {"moonlight": ["luna"]}}, {"wake_words": {"moonlight": ["luna"]}}),
])
def test_config_ack_accepts_false_dotted_and_registry_values(payload, changed):
    assert S._config_ack(payload, {"ok": True, "status": "ok", "persisted": True, "changed": changed})


def test_provider_request_fetches_a_fresh_nonce_for_each_write(monkeypatch):
    calls = []
    def urlopen(req, timeout):
        url = req if isinstance(req, str) else req.full_url
        calls.append((url, req, timeout))
        if url.endswith("/permissions"):
            return io.BytesIO(json.dumps({"control_token": "token-" + str(len(calls))}).encode())
        return io.BytesIO(b'{"ok":true}')
    monkeypatch.setattr(P.urllib.request, "urlopen", urlopen)
    P.provider_request("/providers/config", {"provider": "cloud", "model": "next"})
    P.provider_request("/providers/test", {"provider": "cloud"})
    assert [row[0].split(":8760")[-1] for row in calls] == [
        "/permissions", "/providers/config", "/permissions", "/providers/test"]
    assert calls[1][1].get_header("X-starlight-control") == "token-1"
    assert calls[3][1].get_header("X-starlight-control") == "token-3"
    assert calls[3][2] == 30


def test_http_error_redacts_before_bounding(monkeypatch):
    secret = "private-" + "x" * 400
    def urlopen(req, timeout):
        if isinstance(req, str):
            return io.BytesIO(b'{"control_token":"test-token"}')
        raise urllib.error.HTTPError(req.full_url, 400, "bad", {},
            io.BytesIO(json.dumps({"error": "Rejected " + secret}).encode()))
    monkeypatch.setattr(P.urllib.request, "urlopen", urlopen)
    with pytest.raises(ValueError) as caught:
        P.provider_request("/providers/config", {"api_key": secret})
    assert "private-" not in str(caught.value)
    assert "[redacted]" in str(caught.value)


async def settle(pilot, screen):
    for _ in range(100):
        await pilot.pause(.03)
        if not screen.busy:
            return
    raise AssertionError("Provider UI request did not finish")


@pytest.mark.parametrize("size", [(80, 24), (100, 36)])
def test_actual_f5_provider_dialog_save_test_error_and_reopen(monkeypatch, size):
    saved = snapshot()
    calls = []
    fail = [False]
    def request(path, payload=None):
        if payload is None:
            return copy.deepcopy(saved)
        calls.append((path, copy.deepcopy(payload)))
        if fail[0]:
            raise ValueError("Rejected " + payload.get("api_key", "change"))
        provider = payload["provider"]
        if path.endswith("/config"):
            saved["mode"] = payload["mode"]
            saved["providers"][provider].update(base_url=payload["base_url"], model=payload["model"])
            if "api_key" in payload:
                saved["providers"][provider]["key_configured"] = True
            if payload.get("clear_key"):
                saved["providers"][provider]["key_configured"] = False
            prefix = "cloud" if provider == "cloud" else "local"
            saved["config"][prefix + "_model"] = payload["model"]
            saved["config"]["router_url" if provider == "cloud" else "local_url"] = payload["base_url"]
            saved["active"] = {"provider": provider, "model": payload["model"], "state": "configured"}
            return {"ok": True, "settings": copy.deepcopy(saved), "changed": ["mode", "model"]}
        test = {"ok": False, "error": "HTTP 401", "checked_at": 1234}
        saved["providers"][provider]["last_test"] = test
        return {"ok": False, "test": test, "settings": copy.deepcopy(saved)}
    monkeypatch.setattr(P, "provider_request", request)
    class Host(App):
        def on_mount(self):
            self.push_screen(P.ProviderSettings())
    async def exercise():
        app = Host()
        async with app.run_test(size=size) as pilot:
            screen = app.screen
            await settle(pilot, screen)
            assert not calls, "Opening the dialog must not change settings or test a provider."
            assert "Not tested" in str(screen.query_one("#provider-status", Static).renderable)
            key = screen.query_one("#provider-key", Input)
            assert key.password and key.value == ""
            for button in screen.query(Button):
                assert button.region.bottom <= size[1], "Buttons must remain accessible on a small terminal."
            screen.query_one("#provider-mode", Select).value = "omni"
            screen.query_one("#provider-model", Input).value = "cloud-next"
            key.value = "fake-secret-for-ui-test"
            await pilot.pause()
            assert "fake-secret-for-ui-test" not in app.export_screenshot()
            assert screen.query_one("#provider-test", Button).disabled
            screen.query_one("#provider-save", Button).press()
            await settle(pilot, screen)
            assert saved["mode"] == "omni"
            assert calls[-1][1]["api_key"] == "fake-secret-for-ui-test"
            assert key.value == "" and "Saved." in str(screen.query_one("#provider-message", Static).renderable)
            assert "Configured model: cloud-next" in str(screen.query_one("#provider-status", Static).renderable)
            screen.query_one("#provider-test", Button).press()
            await settle(pilot, screen)
            assert "Test failed" in str(screen.query_one("#provider-status", Static).renderable)
            assert calls[-1] == ("/providers/test", {"provider": "cloud"})
            screen.query_one("#provider-model", Input).value = "cloud-next-two"
            await pilot.pause()
            screen.query_one("#provider-save", Button).press()
            await settle(pilot, screen)
            assert "api_key" not in calls[-1][1], "Blank preserves an existing key."
            screen.query_one("#provider-clear-key", Checkbox).value = True
            await pilot.pause()
            screen.query_one("#provider-save", Button).press()
            await settle(pilot, screen)
            assert calls[-1][1]["clear_key"] is True
            fail[0] = True
            key.value = "failed-ui-secret"
            screen.query_one("#provider-mode", Select).value = "both"
            await pilot.pause()
            screen.query_one("#provider-save", Button).press()
            await settle(pilot, screen)
            assert saved["mode"] == "omni"
            message = str(screen.query_one("#provider-message", Static).renderable)
            assert "failed-ui-secret" not in message and "[redacted]" in message
            count = len(calls)
            await pilot.pause(.2)
            assert len(calls) == count, "Rejected mutations must not retry automatically."
            screen.action_done()
            await pilot.pause()
            app.push_screen(P.ProviderSettings())
            await settle(pilot, app.screen)
            assert app.screen.query_one("#provider-mode", Select).value == "omni"
            assert app.screen.query_one("#provider-key", Input).value == ""
            assert len(calls) == count
    asyncio.run(exercise())


def test_f5_model_mode_opens_explicit_chooser_without_cycling(monkeypatch):
    monkeypatch.setattr(S, "actions", lambda **kw: [("BRAIN", "Requested model mode", "Local", "edit", "llm_mode")])
    monkeypatch.setattr(S, "_post", lambda *a, **kw: pytest.fail("Opening the chooser must not write config"))
    opened = []
    class Host:
        def call_from_thread(self, method, *args):
            return method(*args)
        def push_screen(self, screen, done):
            opened.append(screen)
    assert "Save and Test" in S.run("llm_mode", Host())
    assert isinstance(opened[0], P.ProviderSettings)

def test_generic_settings_uses_fresh_nonce_client_and_keeps_action_contract(monkeypatch):
    calls = []
    def post(payload, *, timeout):
        calls.append((payload, timeout))
        return {"status": "ok", "ok": True, "changed": {"mic_muted": False}}
    monkeypatch.setattr(S, "post_config", post)
    assert S._post("/config", {"mic_muted": False, "owner": "tui4"})
    assert calls == [({"mic_muted": False, "owner": "tui4"}, 30)]
    def fail(payload, *, timeout):
        raise S.ControlError("Control write result is unconfirmed", uncertain=True)
    monkeypatch.setattr(S, "post_config", fail)
    assert not S._post("/config", {"voice_loop": True})
    assert "unconfirmed" in S._post_failure()
    monkeypatch.setattr(S.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(b'{"status":"replaying"}'))
    assert S._post("/debug/wake/replay", {})

def test_tts_controls_follow_the_selected_endpoint_and_reject_failed_ack(monkeypatch):
    monkeypatch.setattr(S, "_FROZEN", False)
    monkeypatch.setattr(S, "_tts_ep", lambda: {"base_url": "http://127.0.0.1:19880"})
    urls = []
    reject = [False]
    def open_url(req, **kwargs):
        urls.append(req if isinstance(req, str) else req.full_url)
        if reject[0]:
            return io.BytesIO(b'{"ok":false,"error":"unsupported"}')
        return io.BytesIO(b'{"ok":true,"enabled":{"moonlight":true},"voices_loaded":["moonlight"],"streaming_mode":false}')
    monkeypatch.setattr(S.urllib.request, "urlopen", open_url)
    assert S._vs() == {"moonlight": True}
    assert S._voice_count_loaded() == 1
    assert S._tts_config()["streaming_mode"] is False
    assert S._voice_post("/voice/enable", "moonlight")
    assert urls == ["http://127.0.0.1:19880" + path for path in ("/voice-state", "/health", "/config", "/voice/enable")]
    reject[0] = True
    assert not S._voice_post("/voice/enable", "moonlight")


def test_unsupported_tts_streaming_is_visible_read_only(monkeypatch):
    data = copy.deepcopy(S._FROZEN_CONFIG)
    data["/config"]["tts_stream_supported"] = False
    monkeypatch.setattr(S, "_FROZEN_CONFIG", data)
    monkeypatch.setattr(S, "_FROZEN", True)
    row = next(row for row in S.actions(force=True) if row[-1] == "tts_streaming")
    assert row[2] == "Unsupported by selected backend"
    assert row[3] == "live"

@pytest.mark.parametrize("committed", [False, True])
def test_persona_save_failure_is_reported_without_crashing_ui(monkeypatch, committed):
    from types import SimpleNamespace
    from . import app as A
    calls, messages = [], []
    def set_persona(key):
        calls.append(key)
        error = OSError("fixture storage failure")
        error.committed = committed
        raise error
    monkeypatch.setattr(A, "PERSONA", SimpleNamespace(current=SimpleNamespace(key="moonlight"), set=set_persona))
    A.StarlightApp.action_persona_to(SimpleNamespace(flash=messages.append), "zero_two")
    assert calls == ["zero_two"]
    assert len(messages) == 1
    assert ("unconfirmed" if committed else "failed") in messages[0]
    assert "persona →" not in messages[0]


def test_persona_direct_choice_does_not_persist_an_intermediate_toggle(monkeypatch):
    from types import SimpleNamespace
    from . import app as A
    calls, messages = [], []
    monkeypatch.setattr(A, "PERSONA", SimpleNamespace(current=SimpleNamespace(key="moonlight"), set=calls.append))
    A.StarlightApp.action_persona_to(SimpleNamespace(flash=messages.append), "zero_two")
    assert calls == ["zero_two"]
    assert messages == ["persona → zero_two"]
