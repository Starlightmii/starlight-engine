"""Provider saves keep configured selectors and survive a dismissed editor."""
import asyncio
import copy
import threading

import pytest
from textual.app import App
from textual.widgets import Button, Input, Static

from . import provider_settings as P
from .store import STORE
from .test_provider_settings import snapshot, settle


@pytest.fixture(autouse=True)
def clean_store(monkeypatch):
    for name, value in (("_m", {}), ("_next", {}), ("_retired_instances", {}),
                        ("_provider_epoch", 0), ("_provider_writes", 0)):
        monkeypatch.setattr(STORE, name, value)


def test_local_auto_editor_does_not_replace_selector_with_detected_model(monkeypatch):
    saved = snapshot()
    saved["providers"]["local"].update(model="observed-local-model", configured_model="auto")
    calls = []
    def request(path, payload=None):
        if payload is not None:
            calls.append(copy.deepcopy(payload))
            saved["providers"]["local"]["base_url"] = payload["base_url"]
            saved["config"]["local_url"] = payload["base_url"]
            return {"ok": True, "settings": copy.deepcopy(saved)}
        return copy.deepcopy(saved)
    monkeypatch.setattr(P, "provider_request", request)
    class Host(App):
        def on_mount(self):
            self.push_screen(P.ProviderSettings(provider="local"))
    async def exercise():
        async with Host().run_test(size=(100, 36)) as pilot:
            screen = pilot.app.screen
            await settle(pilot, screen)
            assert screen.query_one("#provider-model", Input).value == "auto"
            screen.query_one("#provider-url", Input).value = "http://127.0.0.1:8082/v1"
            await pilot.pause()
            screen.query_one("#provider-save", Button).press()
            await settle(pilot, screen)
            assert calls[-1]["model"] == "auto"
            assert "Saved." in str(screen.query_one("#provider-message", Static).renderable)
    asyncio.run(exercise())


def test_successful_http_response_must_acknowledge_requested_model(monkeypatch):
    saved, calls = snapshot(), []
    def request(path, payload=None):
        if payload is None:
            return copy.deepcopy(saved)
        calls.append(copy.deepcopy(payload))
        return {"ok": True, "settings": copy.deepcopy(saved)}
    monkeypatch.setattr(P, "provider_request", request)
    class Host(App):
        def on_mount(self):
            self.push_screen(P.ProviderSettings())
    async def exercise():
        async with Host().run_test(size=(100, 36)) as pilot:
            screen = pilot.app.screen
            await settle(pilot, screen)
            screen.query_one("#provider-model", Input).value = "requested-new-model"
            await pilot.pause()
            screen.query_one("#provider-save", Button).press()
            await settle(pilot, screen)
            message = str(screen.query_one("#provider-message", Static).renderable)
            assert "Saved." not in message
            assert "different saved settings" in message
            assert screen.query_one("#provider-model", Input).value == "requested-new-model"
            await pilot.pause(.1)
            assert len(calls) == 1, "Unconfirmed saves must not replay."
    asyncio.run(exercise())


@pytest.mark.parametrize("failed", [False, True])
def test_reopen_cannot_duplicate_a_pending_provider_request(monkeypatch, failed):
    saved, calls = snapshot(), []
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    def request(path, payload=None):
        if payload is None:
            return copy.deepcopy(saved)
        calls.append(copy.deepcopy(payload))
        entered.set()
        try:
            assert release.wait(5)
            if failed:
                raise ValueError("Synthetic fixture request failed")
            test = {"ok": True, "checked_at": 1700000000}
            saved["providers"]["cloud"]["last_test"] = test
            return {"ok": True, "test": test, "settings": copy.deepcopy(saved)}
        finally:
            finished.set()
    monkeypatch.setattr(P, "provider_request", request)
    class Host(App):
        def on_mount(self):
            self.push_screen(P.ProviderSettings())
    async def exercise():
        try:
            async with Host().run_test(size=(100, 36)) as pilot:
                screen = pilot.app.screen
                await settle(pilot, screen)
                screen.query_one("#provider-test", Button).press()
                for _ in range(40):
                    await pilot.pause(.02)
                    if entered.is_set():
                        break
                assert entered.is_set()
                screen.action_done()
                await pilot.pause()
                pilot.app.push_screen(P.ProviderSettings())
                reopened = pilot.app.screen
                await settle(pilot, reopened)
                assert reopened.query_one("#provider-test", Button).disabled, "A reopened editor must share the pending request."
                assert reopened.query_one("#provider-save", Button).disabled
                release.set()
                for _ in range(60):
                    await pilot.pause(.03)
                    reopened._sync_live()
                    if finished.is_set() and not reopened.query_one("#provider-test", Button).disabled:
                        break
                assert len(calls) == 1
                assert not reopened.query_one("#provider-test", Button).disabled
                if failed:
                    assert "Synthetic fixture request failed" in str(reopened.query_one("#provider-operation", Static).renderable)
                    assert STORE.get("provider_operation")["error"] is True
                else:
                    assert "Test passed" in str(reopened.query_one("#provider-status", Static).renderable)
        finally:
            release.set()
    asyncio.run(exercise())



@pytest.mark.parametrize("suffix", ["/", "/models", "/chat/completions"])
def test_acknowledgement_accepts_normalized_url_and_preserves_auto(suffix):
    saved = snapshot()
    saved["providers"]["local"].update(model="observed-local-model", configured_model="auto")
    payload = {"provider": "local", "mode": "local", "model": "auto",
               "base_url": "http://127.0.0.1:8081/v1" + suffix}
    assert P.provider_save_confirmed(payload, {"ok": True, "settings": saved})


@pytest.mark.parametrize("fault", ["mode", "model", "base", "replace_key", "clear_key",
                                  "partial", "persistence", "application_error"])
def test_provider_acknowledgement_rejects_unconfirmed_fields(fault):
    saved = snapshot()
    payload = {"provider": "cloud", "mode": "local", "model": "cloud-original",
               "base_url": "https://gateway.example/v1"}
    result = {"ok": True, "settings": saved}
    if fault == "mode":
        payload["mode"] = "both"
    elif fault == "model":
        payload["model"] = "different-model"
    elif fault == "base":
        payload["base_url"] = "https://another.fixture.invalid/v1"
    elif fault == "replace_key":
        payload["api_key"] = "synthetic-test-key"
        saved["providers"]["cloud"]["key_configured"] = False
    elif fault == "clear_key":
        payload["clear_key"] = True
    elif fault == "partial":
        result["status"] = "partial"
    elif fault == "persistence":
        result["persisted"] = False
    else:
        result["error"] = "save failed"
    assert not P.provider_save_confirmed(payload, result)


def test_provider_request_reservation_is_exclusive_until_completion():
    assert STORE.begin_provider_write()
    epoch = STORE._provider_epoch
    assert STORE.provider_write_pending()
    assert not STORE.begin_provider_write()
    assert STORE._provider_epoch == epoch
    STORE.end_provider_write("Unconfirmed result", error=True)
    assert not STORE.provider_write_pending()
    assert STORE.get("provider_operation") == {
        "pending": False, "message": "Unconfirmed result", "error": True}
