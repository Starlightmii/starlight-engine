"""Provider settings UI. Only the engine owns configuration and credentials."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any

from textual import work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Select, Static
from .store import STORE

BASE = "http://127.0.0.1:8760"
MODE_LABELS = {"local": "Local", "omni": "Cloud", "both": "Cloud → local fallback"}


def _object(value):
    return value if isinstance(value, dict) else {}


def _text(value, fallback="Unknown"):
    return value[:240] if isinstance(value, str) and value else fallback


def checked_time(value):
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        except (ValueError, OverflowError, OSError):
            return "Unknown"
    return _text(value, "Never")


def connection_label(provider):
    provider = _object(provider)
    test = _object(provider.get("last_test"))
    if not test:
        return "Not tested" + (" · " + _text(provider["state"]) if provider.get("state") in ("error", "unconfigured") else "")
    state = "Test passed" if test.get("ok") is True else "Test failed"
    detail = _text(_object(test.get("error")).get("message") or test.get("error") or test.get("message"), "")
    return state + (" · " + detail if detail else "")


def provider_values(snapshot):
    data = _object(snapshot)
    active = _object(data.get("configured") or data.get("active"))
    providers = _object(data.get("providers"))
    cloud = _object(providers.get("cloud"))
    local = _object(providers.get("local"))
    key = cloud.get("key_configured")
    return {
        "llm_mode": MODE_LABELS.get(data.get("mode"), "Unknown"),
        "provider_effective": _text(active.get("provider")) + " · " + _text(active.get("state"), "Not tested"),
        "provider_effective_model": _text(active.get("display_model") or active.get("model")),
        "provider_cloud_state": connection_label(cloud),
        "provider_local_state": connection_label(local),
        "provider_key": "Configured" if key is True else "Not set" if key is False else "Unknown",
    }


def status_text(snapshot, target="cloud"):
    data = _object(snapshot)
    active = _object(data.get("configured") or data.get("active"))
    item = _object(_object(data.get("providers")).get(target))
    test = _object(item.get("last_test"))
    key = item.get("key_configured")
    return "\n".join((
        "Requested mode: " + MODE_LABELS.get(data.get("mode"), "Unknown"),
        "Effective route (next turn): " + _text(active.get("provider")),
        "Configured model: " + _text(active.get("display_model") or active.get("model")),
        target.title() + " API key: " + ("Configured" if key is True else "Not set" if key is False else "Unknown"),
        target.title() + " connection: " + connection_label(item),
        "Last check: " + checked_time(test.get("checked_at")),
    )) + _last_request_text(data)


def _last_request_text(data):
    last = _object(data.get("last_request"))
    requested = last.get("requested_model") or last.get("model")
    reported = last.get("reported_model")
    value = "\nLast model request: " + _text(requested) if requested else ""
    if reported and reported != requested:
        value += "\nReported model: " + _text(reported)
    return value


def provider_request(path, payload=None):
    """Fresh nonce for each explicit mutation; no automatic retries."""
    headers = {"Content-Type": "application/json"}
    if payload is not None:
        with urllib.request.urlopen(BASE + "/permissions", timeout=5) as response:
            permissions = json.load(response)
        token = _object(permissions).get("control_token")
        if not isinstance(token, str) or not token:
            raise ValueError("Settings authorization is unavailable. Refresh before trying again.")
        headers["X-Starlight-Control"] = token
    request = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode() if payload is not None else None,
        headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            detail = _object(json.load(exc)).get("error")
        except (ValueError, OSError):
            detail = None
        if isinstance(detail, str) and payload and payload.get("api_key"):
            detail = detail.replace(payload["api_key"], "[redacted]")
        raise ValueError(_text(detail, f"Settings request failed (HTTP {exc.code}).")) from None
    if not isinstance(result, dict):
        raise ValueError("The engine did not return a settings response.")
    return result


def valid_snapshot(value):
    return (isinstance(value, dict) and value.get("mode") in MODE_LABELS
            and isinstance(value.get("config"), dict)
            and isinstance(value.get("providers"), dict)
            and isinstance(value["providers"].get("local"), dict)
            and isinstance(value["providers"].get("cloud"), dict))



def configured_model(snapshot, target):
    """The saved selector may be auto while discovery reports a specific model."""
    data = _object(snapshot)
    item = _object(_object(data.get("providers")).get(target))
    for value in (_object(data.get("config")).get(target + "_model"),
                  item.get("configured_model"), item.get("model")):
        if isinstance(value, str):
            return value
    return ""


def _canonical_base(value):
    from urllib.parse import urlsplit, urlunsplit
    parsed = urlsplit(str(value).strip())
    path = parsed.path.rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if path.endswith(suffix):
            path = path[:-len(suffix)].rstrip("/")
            break
    return urlunsplit((parsed.scheme, parsed.netloc.lower(), path or "/v1", "", ""))


def provider_save_confirmed(payload, result):
    data = result.get("settings")
    if (result.get("ok") is not True or result.get("error")
            or result.get("persisted") is False or result.get("status") not in (None, "ok")
            or not valid_snapshot(data)):
        return False
    target = payload.get("provider")
    if target not in ("local", "cloud"):
        return False
    item = data["providers"][target]
    try:
        same_base = ("base_url" not in payload
                     or _canonical_base(item.get("base_url")) == _canonical_base(payload["base_url"]))
    except (ValueError, TypeError):
        return False
    return (same_base
            and ("mode" not in payload or data["mode"] == payload["mode"])
            and ("model" not in payload or configured_model(data, target) == payload["model"].strip())
            and (not payload.get("api_key") or item.get("key_configured") is True)
            and (not payload.get("clear_key") or item.get("key_configured") is False))

class ProviderSettings(ModalScreen):
    """Explicit provider, model, credentials and test controls for F5."""
    BINDINGS = [("escape", "done", "Close")]
    DEFAULT_CSS = """
    ProviderSettings { align: center middle; }
    #provider-dialog { width: 86; max-width: 96%; height: 94%; border: round $accent; padding: 1 2; background: $surface; }
    #provider-form { height: 1fr; }
    #provider-heading { height: auto; text-style: bold; margin-bottom: 1; }
    #provider-status, #provider-message { height: auto; margin-bottom: 1; }
    #provider-message.error, #provider-operation.error { color: $error; }
    #provider-operation { height: auto; }
    #provider-buttons { height: auto; padding-top: 1; }
    #provider-buttons Button { min-width: 10; width: auto; margin-right: 1; }
    #provider-form Input, #provider-form Select { margin-bottom: 1; }
    #provider-form .provider-help { height: auto; color: $text-muted; margin-bottom: 1; }
    """

    def __init__(self, provider="cloud", **kwargs):
        super().__init__(**kwargs)
        self.target = provider if provider in ("local", "cloud") else "cloud"
        self.snapshot: dict[str, Any] = {}
        self.busy = True
        self.painting = False
        self._provider_seen = 0.0

    def compose(self):
        with Vertical(id="provider-dialog"):
            yield Static("Model and provider settings", id="provider-heading", markup=False)
            with VerticalScroll(id="provider-form"):
                yield Static("Loading saved settings…", id="provider-status", markup=False)
                yield Static("", id="provider-feed-status", markup=False)
                yield Static("Requested mode", markup=False)
                yield Select([(label, mode) for mode, label in MODE_LABELS.items()],
                             value="local", allow_blank=False, id="provider-mode")
                yield Static("Edit provider", markup=False)
                yield Select([("Cloud", "cloud"), ("Local", "local")], value=self.target,
                             allow_blank=False, id="provider-target")
                yield Static("API base URL", markup=False)
                yield Input(id="provider-url", placeholder="https://provider.example/v1")
                yield Static("Model ID", markup=False)
                yield Input(id="provider-model", placeholder="Exact API model ID; local also accepts auto")
                yield Static("Replace API key (blank keeps the saved key)", markup=False)
                yield Input(id="provider-key", password=True, placeholder="Never displayed or loaded back")
                yield Checkbox("Remove the saved key for this provider", id="provider-clear-key")
                yield Static("Cloud → local fallback uses cloud first and can continue after passive observations, never after attempted effects. "
                             "Changing a setting does not prove the model is connected. Save before testing.",
                             classes="provider-help", markup=False)
            yield Static("", id="provider-operation", markup=False)
            yield Static("", id="provider-message", markup=False)
            with Horizontal(id="provider-buttons"):
                yield Button("Save", id="provider-save", variant="primary")
                yield Button("Test saved", id="provider-test")
                yield Button("Refresh", id="provider-refresh")
                yield Button("Done", id="provider-done")

    def on_mount(self):
        self._sync_buttons()
        saved = STORE.get("providers")
        if STORE.provider_write_pending() and valid_snapshot(saved):
            self.snapshot = saved
            self.busy = False
            self._populate()
            self._sync_live()
        else:
            self._load()
        self.set_interval(1, self._sync_live)

    def _sync_live(self):
        if self.busy or not self.is_mounted:
            return
        metric = STORE.metric("providers")
        state = STORE.providers_status()
        label = {"live": "Live", "stale": "Stale · last confirmed selection",
                 "disconnected": "Disconnected · last confirmed selection",
                 "unavailable": "Provider data unavailable"}[state]
        self.query_one("#provider-feed-status", Static).update(label)
        if valid_snapshot(metric.value) and metric.t != self._provider_seen:
            self._provider_seen = metric.t
            dirty = self._dirty()
            self.query_one("#provider-status", Static).update(status_text(metric.value, self.target))
            if not dirty:
                self.snapshot = metric.value
                self._populate()
            elif metric.value.get("config") != self.snapshot.get("config") or metric.value.get("mode") != self.snapshot.get("mode"):
                self.query_one("#provider-message", Static).update("Settings changed elsewhere; your draft is kept.")
        self._sync_buttons()

    def _draft(self):
        return {
            "provider": self.target,
            "mode": self.query_one("#provider-mode", Select).value,
            "base_url": self.query_one("#provider-url", Input).value.strip(),
            "model": self.query_one("#provider-model", Input).value.strip(),
        }

    def _dirty(self):
        if not valid_snapshot(self.snapshot):
            return False
        draft = self._draft()
        item = _object(self.snapshot["providers"].get(self.target))
        return (draft["mode"] != self.snapshot["mode"]
                or draft["base_url"] != item.get("base_url", "")
                or draft["model"] != configured_model(self.snapshot, self.target)
                or bool(self.query_one("#provider-key", Input).value)
                or self.query_one("#provider-clear-key", Checkbox).value)

    def _sync_buttons(self):
        if not self.is_mounted:
            return
        loaded = valid_snapshot(self.snapshot)
        available = loaded and STORE.providers_status() == "live"
        busy = self.busy or STORE.provider_write_pending()
        operation = _object(STORE.get("provider_operation"))
        note = self.query_one("#provider-operation", Static)
        note.update(_text(operation.get("message"), ""))
        note.set_class(bool(operation.get("error")), "error")
        dirty = self._dirty() if loaded else False
        self.query_one("#provider-save", Button).disabled = busy or not available or not dirty
        self.query_one("#provider-test", Button).disabled = busy or not available or dirty
        self.query_one("#provider-refresh", Button).disabled = busy
        for query in ("#provider-mode", "#provider-target", "#provider-url", "#provider-model",
                      "#provider-key", "#provider-clear-key"):
            self.query_one(query).disabled = busy or not loaded

    def _populate(self, reset_mode=True):
        self.painting = True
        try:
            item = _object(self.snapshot["providers"].get(self.target))
            if reset_mode:
                self.query_one("#provider-mode", Select).value = self.snapshot["mode"]
            self.query_one("#provider-target", Select).value = self.target
            self.query_one("#provider-url", Input).value = item.get("base_url", "") if isinstance(item.get("base_url"), str) else ""
            self.query_one("#provider-model", Input).value = configured_model(self.snapshot, self.target)
            self.query_one("#provider-key", Input).value = ""
            self.query_one("#provider-clear-key", Checkbox).value = False
            self.query_one("#provider-status", Static).update(status_text(self.snapshot, self.target))
        finally:
            self.painting = False

    def _finish(self, snapshot=None, message="", error=False):
        if not self.is_mounted:
            return
        if valid_snapshot(snapshot):
            if not STORE.accept_providers(snapshot) and valid_snapshot(STORE.get("providers")):
                snapshot = STORE.get("providers")
            self.snapshot = snapshot
            self._provider_seen = STORE.metric("providers").t
            self._populate()
            self.query_one("#provider-feed-status", Static).update("Live" if STORE.providers_status() == "live" else "Stale · last confirmed selection")
        self.busy = False
        status = self.query_one("#provider-message", Static)
        status.update(message)
        status.set_class(error, "error")
        self._sync_buttons()

    @work(thread=True, group="provider-request")
    def _load(self):
        try:
            data = provider_request("/providers")
            if not valid_snapshot(data):
                raise ValueError("Provider settings are unavailable from this engine.")
            self.app.call_from_thread(self._finish, data, "Loaded saved settings.", False)
        except Exception as exc:
            self.app.call_from_thread(self._finish, None, str(exc)[:240], True)

    @work(thread=True, group="provider-request")
    def _write(self, path, payload):
        secret = payload.get("api_key", "")
        completed, message, error = None, "Request not confirmed. Refresh before retrying.", True
        try:
            result = provider_request(path, payload)
            if secret and isinstance(result.get("error"), str):
                result = {**result, "error": result["error"].replace(secret, "[redacted]")}
            if not valid_snapshot(result.get("settings")):
                raise ValueError(_text(result.get("error"), "The engine did not confirm saved settings."))
            if path.endswith("/config"):
                if result.get("ok") is not True:
                    raise ValueError(_text(result.get("error"), "The engine did not save these settings."))
                if not provider_save_confirmed(payload, result):
                    STORE.accept_providers(result["settings"])
                    raise ValueError("The engine returned different saved settings. Refresh before retrying.")
                message, error = "Saved. Connection status is shown separately; test the saved settings when ready.", False
            else:
                error = result.get("ok") is not True
                detail = _object(result.get("test"))
                message = "Connection test passed." if not error else "Connection test failed: " + _text(_object(detail.get("error")).get("message") or detail.get("error") or detail.get("message"), "See saved test status.")
            completed = result["settings"]
            # A dismissed screen must not discard the completed operation.
            STORE.accept_providers(completed)
        except Exception as exc:
            message, error = str(exc), True
        finally:
            if secret:
                message = message.replace(secret, "[redacted]")
            message = message[:300]
            STORE.end_provider_write(message, error)
        try:
            self.app.call_from_thread(self._finish, completed, message, error)
        except RuntimeError:
            # The app closed; the shared operation result is already recorded.
            pass

    def on_button_pressed(self, event):
        key = event.button.id
        if key == "provider-done":
            self.action_done()
            return
        if self.busy or STORE.provider_write_pending():
            return
        if key == "provider-refresh":
            self.busy = True
            self._sync_buttons()
            self._load()
        elif key in ("provider-save", "provider-test"):
            if key == "provider-save":
                payload = self._draft()
                secret = self.query_one("#provider-key", Input).value.strip()
                clear = self.query_one("#provider-clear-key", Checkbox).value
                if not payload["base_url"] or not payload["model"]:
                    self._finish(message="Provide an API base URL and a model ID.", error=True)
                    return
                if secret and clear:
                    self._finish(message="Choose key replacement or removal, not both.", error=True)
                    return
                if secret:
                    payload["api_key"] = secret
                if clear:
                    payload["clear_key"] = True
                self.query_one("#provider-key", Input).value = ""
                path = "/providers/config"
            else:
                if self._dirty():
                    self._finish(message="Save your changes before testing.", error=True)
                    return
                payload, path = {"provider": self.target}, "/providers/test"
            if not STORE.begin_provider_write():
                self._sync_buttons()
                return
            self.busy = True
            self.query_one("#provider-message", Static).update("Saving…" if key == "provider-save" else "Testing saved settings…")
            self._sync_buttons()
            self._write(path, payload)

    def on_select_changed(self, event):
        if self.painting or not valid_snapshot(self.snapshot):
            return
        if event.select.id == "provider-target" and event.value in ("local", "cloud") and event.value != self.target:
            self.target = event.value
            self._populate(reset_mode=False)
        self._sync_buttons()

    def on_input_changed(self, event):
        if not self.painting:
            self._sync_buttons()

    def on_checkbox_changed(self, event):
        self._sync_buttons()

    def action_done(self):
        self.dismiss(None)
