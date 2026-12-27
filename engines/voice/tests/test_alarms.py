"""Persistent local alarms: SQLite storage, scheduling, truthfulness, lock."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from desktop import alarms, os_control


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("STARLIGHT_ALARMS_DB", str(tmp_path / "alarms.db"))
    alarms.reset_for_tests()
    yield
    alarms.reset_for_tests()


def write_lock(tmp_path):
    root = tmp_path / "starlight"
    root.mkdir(parents=True, exist_ok=True)
    (root / "wake_lock.json").write_text(json.dumps({"locked": True}))


def test_parse_at_relative_iso_and_clock(monkeypatch):
    base = datetime(2026, 12, 17, 6, 0, 0).astimezone()
    now = base.timestamp()

    assert alarms.parse_at("in 10 minutes", now=now) == pytest.approx(now + 600)
    assert alarms.parse_at("2 hours from now", now=now) == pytest.approx(now + 7200)
    assert alarms.parse_at("30s", now=now) == pytest.approx(now + 30)
    assert alarms.parse_at("in 1.5 minutes", now=now) == pytest.approx(now + 90)

    expected = base.replace(hour=7, minute=30, second=0).timestamp()
    assert alarms.parse_at("7:30", now=now) == pytest.approx(expected)
    assert alarms.parse_at("at 07:30", now=now) == pytest.approx(expected)
    assert alarms.parse_at("7:30 pm", now=now) == pytest.approx(
        base.replace(hour=19, minute=30, second=0).timestamp())
    assert alarms.parse_at("tomorrow 7am", now=now) == pytest.approx(
        (base + timedelta(days=1)).replace(hour=7, minute=0, second=0).timestamp())

    later = base.replace(hour=10, minute=0, second=0)
    assert alarms.parse_at("7:30", now=later.timestamp()) == pytest.approx(
        (later + timedelta(days=1)).replace(hour=7, minute=30, second=0).timestamp())

    future_iso = (base + timedelta(days=2)).isoformat()
    assert alarms.parse_at(future_iso, now=now) == pytest.approx(
        (base + timedelta(days=2)).timestamp())
    past_iso = (base - timedelta(days=1)).isoformat()
    assert alarms.parse_at(past_iso, now=now) is None
    zulu = (base + timedelta(hours=3)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    assert alarms.parse_at(zulu, now=now) == pytest.approx((base + timedelta(hours=3)).timestamp())

    for bad in ("", "   ", "soon", "0 minutes", "-5 minutes", "in 0 hours",
                "25:00", "12:99", "13pm", "x" * 120, None, 123):
        assert alarms.parse_at(bad, now=now) is None


def test_set_list_status_cancel_snooze_with_receipts():
    label = "\x1b[31mWake\u202e up\x07 " + "x" * 200
    created = alarms.set_alarm(seconds=30, label=label, now=1000)
    assert created["status"] == "completed" and created["verified"] is True
    assert created["data"]["scheduled"] is True
    assert created["data"]["seconds_remaining"] == 30
    assert created["data"]["alarm"]["due_at"] == pytest.approx(1030)
    alarm = created["data"]["alarm"]
    assert alarm["status"] == "scheduled"
    assert "\x1b" not in alarm["label"] and "\u202e" not in alarm["label"]
    assert "\x07" not in alarm["label"] and len(alarm["label"]) <= alarms.MAX_LABEL
    assert alarm["label"].startswith("Wake up") and alarm["label"].endswith("…")
    alarm_id = created["data"]["alarm_id"]

    from_text = alarms.set_alarm(at="in 5 minutes", label="Tea", now=2000)
    assert from_text["status"] == "completed"
    assert from_text["data"]["alarm"]["due_at"] == pytest.approx(2300)

    for bad in (
        alarms.set_alarm(seconds=0),
        alarms.set_alarm(seconds=-1),
        alarms.set_alarm(seconds=86401),
        alarms.set_alarm(seconds=True),
        alarms.set_alarm(seconds="10"),
        alarms.set_alarm(seconds=float("nan")),
        alarms.set_alarm(at="not a time"),
        alarms.set_alarm(),
    ):
        assert bad["status"] == "error" and bad["verified"] is False
        assert bad.get("error")

    listed = alarms.list_alarms()
    assert listed["status"] == "completed" and listed["verified"] is True
    assert listed["data"]["count"] == 2
    assert [a["alarm_id"] for a in listed["data"]["alarms"]] == [alarm_id, from_text["data"]["alarm_id"]]
    assert listed["data"]["next_alarm"]["alarm_id"] == alarm_id
    assert alarms.list_alarms(limit=0)["data"]["count"] == 1
    assert alarms.list_alarms(limit=999)["data"]["count"] == 2
    assert alarms.list_alarms(limit="bad")["status"] == "completed"

    status = alarms.status()
    assert status["status"] == "completed" and status["data"]["scheduled"] == 2
    assert status["data"]["ringing"] == 0
    assert status["data"]["scheduler_running"] is False
    assert status["data"]["next_alarm"]["alarm_id"] == alarm_id

    for bad in (alarms.cancel_alarm("1"), alarms.cancel_alarm(True),
                alarms.cancel_alarm(0), alarms.cancel_alarm(99999)):
        assert bad["status"] == "error" and bad["verified"] is False
    cancelled = alarms.cancel_alarm(alarm_id)
    assert cancelled["status"] == "completed" and cancelled["verified"] is True
    assert cancelled["data"]["cancelled"] is True
    assert cancelled["data"]["alarm"]["status"] == "cancelled"
    assert alarms.cancel_alarm(alarm_id)["status"] == "error"
    assert alarms.list_alarms()["data"]["count"] == 1
    all_rows = alarms.list_alarms(include_finished=True)
    assert all_rows["data"]["count"] == 2
    assert {a["status"] for a in all_rows["data"]["alarms"]} == {"cancelled", "scheduled"}

    for bad_minutes in (0, 61, -1, True, "5", float("nan")):
        assert alarms.snooze_alarm(from_text["data"]["alarm_id"], bad_minutes)["status"] == "error"
    assert alarms.snooze_alarm(99999)["status"] == "error"
    target_id = from_text["data"]["alarm_id"]
    snoozed = alarms.snooze_alarm(target_id, minutes=10, now=3000)
    assert snoozed["status"] == "completed" and snoozed["verified"] is True
    assert snoozed["data"]["alarm"]["due_at"] == pytest.approx(3600)
    assert snoozed["data"]["alarm"]["snoozed_until"] == pytest.approx(3600)
    assert snoozed["data"]["alarm"]["status"] == "scheduled"
    assert alarms.snooze_alarm(alarm_id)["status"] == "error"  # cancelled cannot snooze


def test_dispatch_actions_and_wake_lock(monkeypatch, tmp_path):
    assert alarms.dispatch("bad")["status"] == "error"
    assert alarms.dispatch({"action": "nope"})["status"] == "error"

    created = alarms.dispatch({"action": "set", "seconds": 15, "label": "Check"})
    assert created["status"] == "completed"
    ident = created["data"]["alarm_id"]
    assert alarms.dispatch({"action": "list"})["data"]["count"] == 1
    assert alarms.dispatch({"action": "status"})["data"]["scheduled"] == 1
    assert alarms.dispatch({"action": "snooze", "alarm_id": ident, "minutes": 2})["status"] == "completed"
    assert alarms.dispatch({"action": "cancel", "alarm_id": ident})["status"] == "completed"
    assert alarms.dispatch({"action": "list"})["data"]["count"] == 0

    write_lock(tmp_path)
    monkeypatch.setenv("STARLIGHT_ALARMS_DB", str(tmp_path / "locked.db"))
    locked = alarms.dispatch({"action": "set", "seconds": 15})
    assert locked["status"] == "skipped" and locked["verified"] is False
    assert "locked" in locked["message"].lower()
    assert not (tmp_path / "locked.db").exists()


def test_tick_fires_once_marks_missed_and_announces(monkeypatch):
    callbacks = []
    cues = []
    monkeypatch.setattr(os_control, "play_sound",
                        lambda cue: cues.append(cue) or {
                            "status": "completed", "verified": True, "data": {}})
    alarms.set_announce_callback(callbacks.append)

    first = alarms.set_alarm(seconds=10, label="Wake up", now=1000)
    future = alarms.set_alarm(seconds=5000, label="Future", now=100000)
    assert first["status"] == "completed" and future["status"] == "completed"

    result = alarms.tick(now=1020, ring=True)
    assert result["status"] == "completed"
    assert [a["alarm_id"] for a in result["fired"]] == [first["data"]["alarm_id"]]
    assert result["fired"][0]["label"] == "Wake up"
    assert result["missed"] == []
    assert callbacks == ["Alarm: Wake up."]
    assert cues == ["alarm"]

    again = alarms.tick(now=1030, ring=True)
    assert again["fired"] == [] and again["missed"] == []
    assert callbacks == ["Alarm: Wake up."]  # claimed atomically once
    status = alarms.status()
    assert status["data"]["ringing"] == 1 and status["data"]["scheduled"] == 1
    assert status["data"]["last_tick"] == 1030.0

    # A due alarm older than 24h is recorded as missed, never spoken.
    old = alarms.set_alarm(seconds=600, label="Old", now=1000)  # due 1600
    missed = alarms.tick(now=1600 + 90000, ring=False)
    assert missed["fired"] == []
    assert [a["alarm_id"] for a in missed["missed"]] == [old["data"]["alarm_id"]]
    assert callbacks == ["Alarm: Wake up."] and cues == ["alarm"]
    status = alarms.status()
    missed_rows = [a for a in alarms.list_alarms()["data"]["alarms"]
                   if a["alarm_id"] == old["data"]["alarm_id"]]
    assert missed_rows and missed_rows[0]["status"] == "missed"

    # ring=False fires but never announces.
    third = alarms.set_alarm(seconds=5, label="Silent", now=2000)
    result = alarms.tick(now=2010, ring=False)
    assert [a["alarm_id"] for a in result["fired"]] == [third["data"]["alarm_id"]]
    assert callbacks == ["Alarm: Wake up."] and cues == ["alarm"]


def test_announce_under_wake_lock_does_not_speak_or_play(monkeypatch, tmp_path):
    callbacks = []
    cues = []
    monkeypatch.setattr(os_control, "play_sound",
                        lambda cue: cues.append(cue) or {
                            "status": "completed", "verified": True, "data": {}})
    alarms.set_announce_callback(callbacks.append)
    write_lock(tmp_path)
    alarms.announce("Alarm: Should not speak.")
    assert callbacks == [] and cues == []

    created = alarms.set_alarm(seconds=1, label="Locked", now=500)
    result = alarms.tick(now=510, ring=True)
    assert [a["alarm_id"] for a in result["fired"]] == [created["data"]["alarm_id"]]
    assert callbacks == [] and cues == []


def test_scheduler_start_stop_idempotent_and_status(monkeypatch):
    alarms.reset_for_tests()
    along = []
    callback = along.append
    assert alarms.start_scheduler(callback=callback) is True
    assert alarms.start_scheduler() is False
    assert alarms._CALLBACK is callback
    status = alarms.status()
    assert status["status"] == "completed" and status["data"]["scheduler_running"] is True
    assert alarms.stop_scheduler() is True
    assert alarms.stop_scheduler() is True
    assert alarms.status()["data"]["scheduler_running"] is False
    alarms.reset_for_tests()
    assert alarms._CALLBACK is None
