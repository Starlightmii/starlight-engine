"""Live provider reads remain ordered, fresh and distinct from running tasks."""
import asyncio
import copy
import threading
from datetime import datetime, timedelta, timezone

import pytest
from textual.app import App
from textual.widgets import Button, Input, Select, Static

from . import activity_view, provider_settings as P, store as store_mod
from .mission_strip import mission_signal
from .pages import dash
from .store import Store, STORE
from .test_provider_settings import snapshot


def observed(model="local-current", mode="local", instance="engine-a", sequence=1):
    data = snapshot()
    data["mode"] = mode
    target = "local" if mode == "local" else "cloud"
    data["active"] = {"provider": target, "model": model, "state": "configured"}
    data["configured"] = dict(data["active"])
    data["providers"][target]["model"] = model
    data["config"][target + "_model"] = model
    data["telemetry"] = {"instance_id": instance, "sequence": sequence,
                         "generated_at": datetime.now(timezone.utc).isoformat()}
    return data


@pytest.fixture(autouse=True)
def clean_singleton(monkeypatch):
    monkeypatch.setattr(STORE, "_m", {})
    monkeypatch.setattr(STORE, "_retired_instances", {})
    monkeypatch.setattr(STORE, "_provider_epoch", 0)
    monkeypatch.setattr(STORE, "_provider_writes", 0)


def test_shared_provider_poll_updates_external_changes_and_obeys_floor(monkeypatch):
    current = [observed()]
    calls = []
    def providers():
        calls.append(1)
        return copy.deepcopy(current[0])
    monkeypatch.setattr(store_mod.ENGINE, "providers", providers)
    store = Store()
    store._poll_providers()
    store._poll_providers()
    assert len(calls) == 1
    current[0] = observed("cloud-selected-externally", "omni", sequence=2)
    store._next["providers"] = 0
    store._poll_providers()
    assert store.get("providers")["configured"]["model"] == "cloud-selected-externally"
    assert store.providers_status() == "live"


def test_delayed_get_cannot_overwrite_save_even_after_engine_restart(monkeypatch):
    begun, release = threading.Event(), threading.Event()
    old = observed("old-local")
    def providers():
        begun.set()
        assert release.wait(2)
        return old
    monkeypatch.setattr(store_mod.ENGINE, "providers", providers)
    store = Store()
    worker = threading.Thread(target=store._poll_providers)
    worker.start()
    assert begun.wait(1)
    store.begin_provider_write()
    assert store.accept_providers(observed("saved-cloud", "omni", "engine-b", 1))
    store.end_provider_write()
    release.set()
    worker.join(2)
    assert not worker.is_alive()
    assert store.get("providers")["configured"]["model"] == "saved-cloud"
    assert store._provider_writes == 0


def test_sequences_reject_older_and_retired_instances_but_accept_restart():
    store = Store()
    assert store.accept_providers(observed("new", sequence=20))
    stamp = store.metric("providers").t
    assert not store.accept_providers(observed("late", sequence=19))
    assert store.metric("providers").t == stamp
    assert store.accept_providers(observed("restarted", instance="engine-b", sequence=1))
    assert not store.accept_providers(observed("late-old-instance", sequence=1000))
    assert store.get("providers")["configured"]["model"] == "restarted"


def test_server_age_disconnect_and_recovery_are_distinct(monkeypatch):
    store = Store()
    old = observed()
    old["telemetry"]["generated_at"] = (datetime.now(timezone.utc) - timedelta(seconds=20)).isoformat()
    store.accept_providers(old)
    assert store.providers_status() == "stale"
    def offline():
        raise store_mod.EngineOffline("/providers", .1)
    monkeypatch.setattr(store_mod.ENGINE, "providers", offline)
    store._poll_providers()
    assert store.providers_status() == "disconnected"
    assert store.get("providers")["configured"]["model"] == "local-current"
    store.accept_providers(observed("recovered", sequence=2))
    assert store.providers_status() == "live"


def test_current_configuration_does_not_relabel_running_task_or_last_request():
    saved = observed("next-cloud", "omni")
    saved["last_request"] = {"model": "earlier-request", "reported_model": "gateway-upstream"}
    STORE.accept_providers(saved)
    STORE._set("stats", {"activity": {"provider": {"model": "old-static"},
        "active": [{"model": "running-local", "provider": "local", "updated": 2}]}}, "/stats")
    data = activity_view.view()
    assert data["provider"]["model"] == "next-cloud"
    assert data["active"][0]["model"] == "running-local"
    assert data["last_request"]["model"] == "earlier-request"
    assert mission_signal(True, data, dashboard=True)[2] == "running-local"
    STORE._set("providers_connected", False, "/providers")
    stale = activity_view.view()
    assert stale["provider_stale"] is True
    assert stale["active"][0]["model"] == "running-local"
    stale["active"] = []
    assert mission_signal(True, stale)[1] == "△ MODEL DATA STALE"


def test_missing_task_model_never_inherits_new_configuration_or_historical_stats():
    data = {"provider": {"model": "newly-selected"}, "active": [{"updated": 1, "phase": "tool"}]}
    assert mission_signal(True, data, dashboard=True)[2] == "Task model not reported"
    assert dash._llm_model({"activity": data}) == "Task model not reported"
    assert dash._llm_model({"llm_model": "old-response", "model": "old-resident",
                           "llm_mode": "omni", "activity": {}}) == "Configured model not reported"


def test_structured_failure_and_reported_model_are_explicit():
    data = observed("route-alias", "omni")
    data["providers"]["cloud"]["last_test"] = {"ok": False, "error": {"code": "timeout", "message": "Provider check timed out"}}
    data["last_request"] = {"requested_model": "route-alias", "model": "route-alias",
                            "reported_model": "upstream-model"}
    message = P.status_text(data)
    assert "Provider check timed out" in message
    assert "Last model request: route-alias" in message
    assert "Reported model: upstream-model" in message


def test_actual_textual_dialog_live_update_preserves_draft_and_marks_disconnect(monkeypatch):
    saved = [observed()]
    calls = []
    def request(path, payload=None):
        calls.append((path, payload))
        assert payload is None, "This live-display test never writes a setting."
        return copy.deepcopy(saved[0])
    monkeypatch.setattr(P, "provider_request", request)
    class Host(App):
        def on_mount(self):
            self.push_screen(P.ProviderSettings())
    async def exercise():
        app = Host()
        async with app.run_test(size=(100, 36)) as pilot:
            screen = app.screen
            for _ in range(60):
                await pilot.pause(.03)
                if not screen.busy:
                    break
            assert not screen.busy
            screen.query_one("#provider-mode", Select).value = "both"
            screen.query_one("#provider-model", Input).value = "my-unsaved-model"
            screen.query_one("#provider-key", Input).value = "my-unsaved-secret"
            await pilot.pause()
            saved[0] = observed("cloud-from-another-window", "omni", sequence=2)
            STORE.accept_providers(saved[0])
            screen._sync_live()
            assert screen.query_one("#provider-model", Input).value == "my-unsaved-model"
            assert screen.query_one("#provider-key", Input).value == "my-unsaved-secret"
            assert screen.query_one("#provider-mode", Select).value == "both"
            assert "cloud-from-another-window" in str(screen.query_one("#provider-status", Static).renderable)
            assert "Settings changed elsewhere; your draft is kept." in str(screen.query_one("#provider-message", Static).renderable)
            STORE._set("providers_connected", False, "/providers")
            screen._sync_live()
            assert "Disconnected" in str(screen.query_one("#provider-feed-status", Static).renderable)
            assert screen.query_one("#provider-save", Button).disabled
            assert all(payload is None for _, payload in calls)
            screen.action_done()
    asyncio.run(exercise())
