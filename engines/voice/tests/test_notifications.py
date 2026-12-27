"""Notification reader: sanitization, bounds, CLI fallbacks and BecomeMonitor."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess

import pytest

from desktop import notifications


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("STARLIGHT_NOTIFICATIONS_PATH", str(tmp_path / "notifications.jsonl"))
    monkeypatch.setattr(notifications, "STORE_PATH", None)
    notifications.reset_for_tests()
    yield
    notifications.reset_for_tests()


def proc(stdout="", stderr="", code=0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def notify_body(summary="Ping", text="Hello", **overrides):
    body = ["TestApp", 0, "icon", summary, text, [], {}, 5000]
    for key, value in overrides.items():
        index = {"app": 0, "replaces_id": 1, "icon": 2, "summary": 3,
                 "body": 4, "actions": 5, "hints": 6, "expire": 7}[key]
        body[index] = value
    return body


def test_parse_notify_body_sanitizes_and_tags_untrusted():
    long_text = "x" * 800
    body = notify_body(
        summary="\x1b[31mAlert\x1b[0m \u202eurgent\u2066 " + "s" * 400,
        text="hello\x00world\x07 " + long_text,
        actions=["default", "open\x1b[2J", 42, {"not": "a string"}],
        hints={
            "urgency": "high",
            "image-data": ["raw", "bytes", "too", "many", "values"],
            "score": 1.23456,
            "flag": True,
            "count": 7,
            "object": {"nested": "dropped"},
        },
        replaces_id=-5,
        expire=10**12,
    )
    record = notifications.parse_notify_body(body)
    assert record["untrusted_content"] is True
    assert record["app"] == "TestApp" and record["source"] == "dbus"
    assert "\x1b" not in record["summary"] and "\u202e" not in record["summary"]
    assert record["summary"].startswith("Alert urgent") and len(record["summary"]) <= 300
    assert record["summary"].endswith("…")
    assert "\x00" not in record["body"] and len(record["body"]) <= notifications.MAX_TEXT
    assert record["body"].endswith("…")
    assert record["actions"] == ["default", "open"]
    assert all(isinstance(a, str) and len(a) <= 80 for a in record["actions"])
    assert record["hints"]["urgency"] == "high"
    assert record["hints"]["score"] == 1.235 and record["hints"]["flag"] is True
    assert "object" not in record["hints"]
    assert len(record["hints"]["image-data"]) <= 8
    assert record["replaces_id"] == 0
    assert record["expire_timeout"] == 86_400_000
    assert notifications.parse_dbus_notify is notifications.parse_notify_body
    assert notifications.parse_notify is notifications.parse_notify_body

    with pytest.raises(ValueError):
        notifications.parse_notify_body(["too", "short"])


def test_parse_notify_signal_forms_and_rejections():
    body = notify_body(summary="Build", text="done")
    message_like = type("Msg", (), {
        "interface": notifications.NOTIFY_INTERFACE,
        "member": notifications.NOTIFY_MEMBER,
        "body": body,
    })()
    entry = notifications.parse_notify_signal(message_like)
    assert entry["summary"] == "Build" and entry["untrusted_content"] is True
    wrong_iface = type("Msg", (), {
        "interface": "org.example.Other", "member": "Notify", "body": body})()
    wrong_member = type("Msg", (), {
        "interface": notifications.NOTIFY_INTERFACE, "member": "Other", "body": body})()
    missing_body = type("Msg", (), {
        "interface": notifications.NOTIFY_INTERFACE, "member": "Notify", "body": None})()
    assert notifications.parse_notify_signal(wrong_iface) is None
    assert notifications.parse_notify_signal(wrong_member) is None
    assert notifications.parse_notify_signal(missing_body) is None

    for parsed in (
        notifications.parse_notify_signal(notifications.NOTIFY_INTERFACE,
                                          notifications.NOTIFY_MEMBER, body),
        notifications.parse_notify_signal((notifications.NOTIFY_INTERFACE,
                                           notifications.NOTIFY_MEMBER, body)),
        notifications.parse_notify_signal(body),
        notifications.parse_notify_signal(interface=notifications.NOTIFY_INTERFACE,
                                          member=notifications.NOTIFY_MEMBER, body=body),
    ):
        assert parsed is not None
        assert parsed["summary"] == "Build" and parsed["body"] == "done"
        assert parsed["untrusted_content"] is True

    assert notifications.parse_notify_signal(
        notifications.NOTIFY_INTERFACE, notifications.NOTIFY_MEMBER, ["bad"]) is None
    assert notifications.parse_notify_signal("other", "Notify", body) is None
    assert notifications.parse_dbus_message is notifications.parse_notify_signal


def test_bounded_flags_ring_cap_and_app_filter(monkeypatch):
    monkeypatch.setattr(notifications, "cli_fallback_notifications", lambda: [])
    assert notifications._bounded_flag(True) is True
    assert notifications._bounded_flag(0) is False
    assert notifications._bounded_flag("yes") is True
    assert notifications._bounded_flag("off") is False
    assert notifications._bounded_flag(None) is False

    with pytest.raises(ValueError):
        notifications.record_notification("not-a-dict")

    for index in range(60):
        notifications.record_notification({
            "app": "Discord" if index % 2 == 0 else "Firefox",
            "summary": f"n{index:02d}",
            "body": f"message {index}",
            "count": -5 if index == 58 else 10**9 if index == 59 else index,
            "count_only": "yes" if index == 58 else 0,
            "urgent": "no" if index == 58 else True,
            "timestamp": 1000 + index,
        }, persist=False)
    items = notifications.get_latest_notifications(limit=100)
    assert len(items) == notifications.MAX_RING == 50
    assert items[0]["summary"] == "n59" and items[-1]["summary"] == "n10"
    assert [item["summary"] for item in items] == sorted(
        [item["summary"] for item in items], reverse=True)
    assert all(item["untrusted_content"] is True for item in items)

    filtered = notifications.get_latest_notifications(limit=50, app_filter="disc")
    assert filtered and all(item["app"] == "Discord" for item in filtered)
    assert notifications.get_latest_notifications(limit=0)[0]["summary"] == "n59"
    assert len(notifications.get_latest_notifications(limit="bad")) == 5

    # Count clamps and bounded flags are preserved in records.
    all_items = notifications.get_latest_notifications(limit=50)
    by_summary = {item["summary"]: item for item in all_items}
    assert by_summary["n58"]["count"] == 0 and by_summary["n58"]["count_only"] is True
    assert by_summary["n58"]["urgent"] is False
    assert by_summary["n59"]["count"] == 1_000_000
    notifications.clear_notifications()
    assert notifications.get_latest_notifications(limit=5) == []


def test_bounded_jsonl_persistence_env_override_and_reload(monkeypatch, tmp_path):
    path = notifications.store_path()
    assert path == tmp_path / "notifications.jsonl"

    explicit = tmp_path / "explicit.jsonl"
    monkeypatch.setattr(notifications, "STORE_PATH", explicit)
    assert notifications.store_path() == explicit
    monkeypatch.setattr(notifications, "STORE_PATH", None)

    for index in range(205):
        notifications.record_notification({
            "app": "App", "summary": f"p{index:03d}", "body": "x",
            "timestamp": 2000 + index,
        })
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == notifications.MAX_PERSISTED == 200
    first = json.loads(lines[0])
    last = json.loads(lines[-1])
    assert first["summary"] == "p005" and last["summary"] == "p204"
    assert first["untrusted_content"] is True and last["untrusted_content"] is True

    # Malformed rows are ignored on reload; the ring is rebuilt from disk.
    with path.open("a", encoding="utf-8") as handle:
        handle.write("{not json\n")
    notifications.clear_notifications()
    loaded = notifications.get_latest_notifications(limit=5)
    assert [item["summary"] for item in loaded] == ["p204", "p203", "p202", "p201", "p200"]

    # Oversized stores only keep the bounded tail; no unbounded read.
    huge = tmp_path / "huge.jsonl"
    rows = [json.dumps({"app": "A", "summary": f"h{i}", "body": "y" * 80})
            for i in range(6000)]
    huge.write_text("\n".join(rows) + "\n", encoding="utf-8")
    assert huge.stat().st_size > 512 * 1024
    monkeypatch.setenv("STARLIGHT_NOTIFICATIONS_PATH", str(huge))
    notifications.clear_notifications()
    tail = notifications.get_latest_notifications(limit=1)
    assert tail[0]["summary"] == "h5999" and tail[0]["untrusted_content"] is True


def test_cli_fallbacks_dunst_mako_swaync_are_sanitized_and_count_only(monkeypatch):
    def which_only(allowed):
        return lambda name: f"/usr/bin/{name}" if name == allowed else None

    def run_for(by_name):
        def fake(argv, timeout=3.0):
            return by_name[argv[0]](argv)
        return fake

    # dunstctl JSON history -> normalized, sanitized, untrusted.
    monkeypatch.setattr(notifications.shutil, "which", which_only("dunstctl"))
    monkeypatch.setattr(notifications, "_run_cli", run_for({
        "dunstctl": lambda argv: proc(json.dumps({
            "type": "history",
            "data": [{"appname": "Discord", "summary": "Ping\x1b[31m",
                      "body": "hello\u202e", "timestamp": 123}],
        })),
    }))
    dunst = notifications.cli_fallback_notifications()
    assert len(dunst) == 1
    assert dunst[0]["app"] == "Discord" and dunst[0]["untrusted_content"] is True
    assert "\x1b" not in dunst[0]["summary"] and "\u202e" not in dunst[0]["body"]

    # makoctl plain lines (not JSON) become a bounded summary/body.
    monkeypatch.setattr(notifications.shutil, "which", which_only("makoctl"))
    monkeypatch.setattr(notifications, "_run_cli", run_for({
        "makoctl": lambda argv: proc("line one\x1b[0m\nline two\nline three\n"),
    }))
    mako = notifications.cli_fallback_notifications()
    assert len(mako) == 1
    assert mako[0]["app"] == "mako" and mako[0]["summary"] == "line one"
    assert "\x1b" not in json.dumps(mako)

    # swaync-client exposes only a count; never invent notification text.
    monkeypatch.setattr(notifications.shutil, "which", which_only("swaync-client"))
    monkeypatch.setattr(notifications, "_run_cli", run_for({
        "swaync-client": lambda argv: proc("3\n"),
    }))
    swaync = notifications.cli_fallback_notifications()
    assert len(swaync) == 1
    assert swaync[0]["count"] == 3 and swaync[0]["count_only"] is True
    assert swaync[0]["app"] == "swaync" and swaync[0]["untrusted_content"] is True
    assert "count" in swaync[0]["body"].lower()
    monkeypatch.setattr(notifications, "_run_cli", lambda argv, timeout=3.0: proc("0\n"))
    assert notifications.cli_fallback_notifications() == []

    monkeypatch.setattr(notifications.shutil, "which", lambda name: None)
    assert notifications.cli_fallback_notifications() == []


def test_get_latest_uses_cli_fallback_when_empty(monkeypatch):
    monkeypatch.setattr(notifications, "cli_fallback_notifications", lambda: [{
        "app": "cli", "summary": "Fallback", "body": "text", "source": "cli"}])
    items = notifications.get_latest_notifications(limit=5)
    assert len(items) == 1 and items[0]["summary"] == "Fallback"
    assert items[0]["untrusted_content"] is True


def test_become_monitor_exact_spec_and_fake_connection(monkeypatch):
    spec = notifications.monitor_request()
    assert isinstance(spec, dict) and isinstance(spec, notifications.BecomeMonitorRequest)
    assert spec == notifications.BECOME_MONITOR_SPEC
    assert spec == {
        "destination": "org.freedesktop.DBus",
        "path": "/org/freedesktop/DBus",
        "interface": "org.freedesktop.DBus.Monitoring",
        "member": "BecomeMonitor",
        "signature": "asu",
        "body": [["type='signal',interface='org.freedesktop.Notifications',member='Notify'"], 0],
    }
    assert spec.destination == "org.freedesktop.DBus"
    assert spec.path == "/org/freedesktop/DBus"
    assert spec.interface == "org.freedesktop.DBus.Monitoring"
    assert spec.member == "BecomeMonitor"
    assert spec.signature == "asu"
    assert spec.body == [[notifications.NOTIFY_MATCH_RULE], 0]
    assert "eavesdrop" not in spec.body[0][0]
    assert notifications.NOTIFY_MATCH_RULE == (
        "type='signal',interface='org.freedesktop.Notifications',member='Notify'")

    monkeypatch.setattr(notifications.importlib.util, "find_spec", lambda name: None)
    seen = []

    class FakeConnection:
        async def call(self, request):
            seen.append(request)
            return {"reply": "ok"}

    result = asyncio.run(notifications.become_monitor(FakeConnection()))
    assert result == {"reply": "ok"}
    assert len(seen) == 1 and seen[0] == spec
    assert seen[0].member == "BecomeMonitor" and seen[0].body == spec.body

    # Sync connection double is also accepted without leaking a coroutine.
    sync_seen = []
    class SyncConnection:
        def call(self, request):
            sync_seen.append(request)
            return {"sync": True}

    assert asyncio.run(notifications.become_monitor(SyncConnection())) == {"sync": True}
    assert sync_seen[0].signature == "asu"


def test_monitor_start_stop_idempotent_without_library(monkeypatch):
    monkeypatch.setattr(notifications.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(notifications, "cli_fallback_notifications", lambda: [])
    notifications.reset_for_tests()
    assert notifications.start_monitor() is True
    assert notifications.start_monitor() is False
    status = notifications.monitor_status()
    assert status["running"] is True
    assert status["library_available"] is False
    assert status["interface"] == "org.freedesktop.DBus.Monitoring"
    assert status["member"] == "BecomeMonitor"
    assert status["match_rule"] == notifications.NOTIFY_MATCH_RULE
    assert notifications.stop_monitor() is True
    assert notifications.stop_monitor() is True
    status = notifications.monitor_status()
    assert status["running"] is False and status["backend"] is None

    # No signals are fabricated and no notification is stored by the no-op loop.
    assert notifications.get_latest_notifications(limit=5) == []
