"""CPU-only desktop control: honest receipts, no shell, untrusted data tags."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import wave

import pytest

from desktop import os_control


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setattr(os_control, "SFX_DIR", tmp_path / "sfx")
    # Never let a stale lock from another test suppress direct helpers.
    monkeypatch.delenv("STARLIGHT_LOCKED", raising=False)
    yield


def proc(stdout="", stderr="", code=0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def write_lock(tmp_path):
    root = tmp_path / "starlight"
    root.mkdir(parents=True, exist_ok=True)
    (root / "wake_lock.json").write_text(json.dumps({"locked": True}))


def test_run_uses_fixed_argv_never_shell_and_reports_errors(monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return proc(stdout="ok")

    monkeypatch.setattr(os_control.subprocess, "run", fake_run)
    result = os_control._run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], timeout=2.0)
    assert result.stdout == "ok"
    assert seen["argv"] == ["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"]
    assert "shell" not in seen["kwargs"] or seen["kwargs"]["shell"] is False
    assert seen["kwargs"]["timeout"] == 2.0
    assert seen["kwargs"]["capture_output"] is True and seen["kwargs"]["text"] is True

    for error, expected in [
        (FileNotFoundError("missing"), "Required command not found: wpctl"),
        (PermissionError("denied"), "Permission denied running wpctl"),
        (subprocess.TimeoutExpired("wpctl", 2.0), "wpctl timed out after 2s"),
    ]:
        def raise_error(*a, _error=error, **k):
            raise _error

        monkeypatch.setattr(os_control.subprocess, "run", raise_error)
        with pytest.raises(RuntimeError) as caught:
            os_control._run(["wpctl", "get-volume"], timeout=2.0)
        assert expected in str(caught.value)


def test_parse_and_get_volume_receipt(monkeypatch):
    assert os_control.parse_volume_output("Volume: 0.10 [MUTED]\n") == {
        "raw": 0.10, "percent": 10.0, "muted": True}
    assert os_control.parse_volume_output("Volume: 0.55") == {
        "raw": 0.55, "percent": 55.0, "muted": False}
    assert os_control.parse_volume_output("garbage") is None

    monkeypatch.setattr(os_control, "_run", lambda *a, **k: proc("Volume: 0.42\n"))
    receipt = os_control.get_volume()
    assert receipt["status"] == "completed" and receipt["verified"] is True
    assert receipt["data"]["percent"] == 42.0
    assert "42%" in receipt["message"]

    monkeypatch.setattr(os_control, "_run", lambda *a, **k: proc("", "no sink", 1))
    failed = os_control.get_volume()
    assert failed["status"] == "error" and failed["verified"] is False
    assert "wpctl failed (exit 1)" in failed["error"] and "no sink" in failed["error"]

    def missing(*a, **k):
        raise RuntimeError("Required command not found: wpctl")

    monkeypatch.setattr(os_control, "_run", missing)
    failed = os_control.get_volume()
    assert failed["status"] == "error" and "not found" in failed["error"]


def test_set_volume_verifies_readback_and_bounds(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        if argv[:2] == ["wpctl", "get-volume"]:
            return proc("Volume: 0.30\n")
        if argv[:2] == ["wpctl", "set-volume"]:
            return proc("")
        raise AssertionError(argv)

    reads = iter(["Volume: 0.20\n", "Volume: 0.30\n"])
    monkeypatch.setattr(os_control, "_run", lambda argv, **k: (
        calls.append(list(argv)) or (proc(next(reads)) if argv[1] == "get-volume"
                                     else fake_run(argv, **k))))
    result = os_control.set_volume(30)
    assert result["status"] == "completed" and result["verified"] is True
    assert result["data"]["requested_percent"] == 30.0
    assert result["data"]["percent"] == 30.0
    assert result["data"]["before_percent"] == 20.0
    assert calls[-2] == ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "0.3000"]

    # A readback that does not match is reported as failure, never success.
    reads = iter(["Volume: 0.20\n", "Volume: 0.55\n"])
    monkeypatch.setattr(os_control, "_run", lambda argv, **k: (
        proc(next(reads)) if argv[1] == "get-volume" else proc("")))
    mismatch = os_control.set_volume(30)
    assert mismatch["status"] == "error" and mismatch["verified"] is False
    assert "readback" in mismatch["error"].lower()

    for bad in ("50", True, float("nan"), None):
        assert os_control.set_volume(bad)["status"] == "error"
    # Out of range is clamped to the documented 0..100 bounds.
    reads = iter(["Volume: 0.20\n", "Volume: 1.00\n"])
    monkeypatch.setattr(os_control, "_run", lambda argv, **k: (
        proc(next(reads)) if argv[1] == "get-volume" else proc("")))
    clamped = os_control.set_volume(150)
    assert clamped["status"] == "completed" and clamped["data"]["percent"] == 100.0


def test_adjust_volume_and_mute_readback(monkeypatch):
    def adjust_run(argv, **kwargs):
        if argv[1] == "get-volume":
            return proc("Volume: 0.47\n")
        if argv[1] == "set-volume":
            return proc("")
        raise AssertionError(argv)

    reads = iter(["Volume: 0.47\n", "Volume: 0.47\n", "Volume: 0.52\n"])
    monkeypatch.setattr(os_control, "_run", lambda argv, **k: (
        proc(next(reads)) if argv[1] == "get-volume" else adjust_run(argv, **k)))
    result = os_control.adjust_volume(5)
    assert result["status"] == "completed" and result["data"]["percent"] == 52.0
    monkeypatch.setattr(os_control, "_run", lambda *a, **k: proc("Volume: 0.47\n"))
    assert os_control.adjust_volume("nan")["status"] == "error"

    assert os_control.set_mute("yes")["status"] == "error"
    assert os_control.set_mute(1)["status"] == "error"

    reads = iter(["Volume: 0.50 [MUTED]\n"])
    monkeypatch.setattr(os_control, "_run", lambda argv, **k: (
        proc(next(reads)) if argv[1] == "get-volume" else proc("")))
    muted = os_control.set_mute(True)
    assert muted["status"] == "completed" and muted["verified"] is True
    assert muted["data"]["muted"] is True and muted["data"]["requested_muted"] is True

    reads = iter(["Volume: 0.50\n"])
    monkeypatch.setattr(os_control, "_run", lambda argv, **k: (
        proc(next(reads)) if argv[1] == "get-volume" else proc("")))
    mismatch = os_control.set_mute(True)
    assert mismatch["status"] == "error" and mismatch["verified"] is False


def test_brightness_parse_get_set_verify(monkeypatch):
    parsed = os_control.parse_brightness_info("intel_backlight,backlight,480,48%,1000\n")
    assert parsed == {"device": "intel_backlight", "class": "backlight",
                      "current": 480, "max": 1000, "percent": 48.0}
    assert os_control.parse_brightness_info("broken") is None

    monkeypatch.setattr(os_control, "_run",
                        lambda *a, **k: proc("intel_backlight,backlight,480,48%,1000\n"))
    got = os_control.get_brightness()
    assert got["status"] == "completed" and got["data"]["percent"] == 48.0

    monkeypatch.setattr(os_control, "_run", lambda *a, **k: proc("", "no device", 2))
    assert os_control.get_brightness()["status"] == "error"

    calls = []
    reads = iter([
        "intel_backlight,backlight,480,48%,1000\n",
        "intel_backlight,backlight,700,70%,1000\n",
    ])

    def set_run(argv, **k):
        calls.append(list(argv))
        if argv[:2] == ["brightnessctl", "-m"]:
            return proc(next(reads))
        return proc("")

    monkeypatch.setattr(os_control, "_run", set_run)
    result = os_control.set_brightness(70)
    assert result["status"] == "completed" and result["verified"] is True
    assert result["data"]["requested_percent"] == 70.0
    assert result["data"]["percent"] == 70.0
    assert ["brightnessctl", "set", "70%"] in calls

    reads = iter([
        "intel_backlight,backlight,480,48%,1000\n",
        "intel_backlight,backlight,250,25%,1000\n",
    ])
    monkeypatch.setattr(os_control, "_run", lambda argv, **k: (
        proc(next(reads)) if argv[:2] == ["brightnessctl", "-m"] else proc("")))
    mismatch = os_control.set_brightness(70)
    assert mismatch["status"] == "error" and "readback" in mismatch["error"].lower()
    assert os_control.set_brightness("60")["status"] == "error"


def test_wallpaper_backend_order_and_verification(monkeypatch):
    monkeypatch.setattr(os_control.shutil, "which",
                        lambda name: f"/usr/bin/{name}" if name in ("awww", "swww", "hyprpaper") else None)
    assert os_control.wallpaper_backend() == "awww"

    monkeypatch.setattr(os_control.shutil, "which",
                        lambda name: f"/usr/bin/{name}" if name in ("swww", "hyprpaper") else None)
    assert os_control.wallpaper_backend() == "swww"

    monkeypatch.setattr(os_control.shutil, "which",
                        lambda name: f"/usr/bin/{name}" if name == "hyprpaper" else None)
    assert os_control.wallpaper_backend() == "hyprpaper"

    monkeypatch.setattr(os_control.shutil, "which", lambda name: None)
    assert os_control.wallpaper_backend() is None
    assert os_control.get_wallpaper()["status"] == "error"
    assert os_control.set_wallpaper("/tmp/wall.jpg")["status"] == "error"

    calls = []
    monkeypatch.setattr(os_control.shutil, "which",
                        lambda name: "/usr/bin/awww" if name == "awww" else None)

    def awww_run(argv, **k):
        calls.append(list(argv))
        if argv[1:] == ["img", "/tmp/wall.jpg"]:
            return proc("")
        if argv[1:] == ["query"]:
            return proc(": eDP-1: 1920x1080, currently displaying: image: /tmp/wall.jpg\n")
        raise AssertionError(argv)

    monkeypatch.setattr(os_control, "_run", awww_run)
    changed = os_control.set_wallpaper("/tmp/wall.jpg")
    assert changed["status"] == "completed" and changed["verified"] is True
    assert changed["data"]["backend"] == "awww"
    assert calls == [["awww", "img", "/tmp/wall.jpg"], ["awww", "query"]]

    monkeypatch.setattr(os_control, "_run", lambda argv, **k: proc(
        ": eDP-1: currently displaying: image: /tmp/other.jpg\n" if argv[1] == "query" else ""))
    unverified = os_control.set_wallpaper("/tmp/wall.jpg")
    assert unverified["status"] == "error" and unverified["verified"] is False

    # hyprpaper preload -> bind -> listloaded verification.
    monkeypatch.setattr(os_control.shutil, "which",
                        lambda name: "/usr/bin/hyprpaper" if name == "hyprpaper" else None)
    calls = []

    def hypr_run(argv, **k):
        calls.append(list(argv))
        if argv[1] == "listloaded":
            return proc("/tmp/wall.jpg\n")
        return proc("")

    monkeypatch.setattr(os_control, "_run", hypr_run)
    hypr = os_control.set_wallpaper("/tmp/wall.jpg")
    assert hypr["status"] == "completed" and hypr["verified"] is True
    assert calls == [
        ["hyprpaper", "preload", "/tmp/wall.jpg"],
        ["hyprpaper", "wallpaper", ",/tmp/wall.jpg"],
        ["hyprpaper", "listloaded"],
    ]
    for bad in ("", "bad\npath.jpg", "x\x00y", "/" + "a" * 700):
        assert os_control.set_wallpaper(bad)["status"] == "error"


def test_sound_cues_and_players(monkeypatch):
    created = []
    synth = os_control._synthesize_cue

    def recording_synth(name, path):
        created.append(name)
        return synth(name, path)

    monkeypatch.setattr(os_control, "_synthesize_cue", recording_synth)
    path = os_control.ensure_cue("Chime")
    assert path.name == "chime.wav"
    assert path.is_file() and path.stat().st_size > 44
    with wave.open(str(path), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getframerate() == 48000
        assert wav.getnframes() > 0
    again = os_control.ensure_cue("chime")
    assert again == path and created == ["chime"]

    assert os_control.play_sound("track.mp3")["status"] == "error"
    assert os_control.play_sound("../escape")["status"] == "error"
    assert os_control.play_sound("x" * 40)["status"] == "error"

    popens = []

    class FakeProcess:
        pid = 4321

        def __init__(self, argv, **kwargs):
            self.argv = list(argv)
            self.kwargs = kwargs
            self.terminated = False
            popens.append(self)

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            self.terminated = True

    monkeypatch.setattr(os_control.shutil, "which",
                        lambda name: "/usr/bin/pw-play" if name == "pw-play" else None)
    monkeypatch.setattr(os_control.subprocess, "Popen",
                        lambda argv, **kwargs: FakeProcess(argv, **kwargs))
    result = os_control.play_sound("chime")
    assert result["status"] == "completed" and result["verified"] is True
    assert result["data"]["non_blocking"] is True
    assert result["data"]["player"] == "/usr/bin/pw-play"
    assert popens[-1].argv == ["/usr/bin/pw-play", str(path)]
    assert popens[-1].kwargs["shell"] is False
    assert popens[-1].kwargs["env"]["PIPEWIRE_LATENCY"] == "128/48000"

    # paplay fallback is used only when pw-play is absent.
    popens.clear()
    monkeypatch.setattr(os_control.shutil, "which",
                        lambda name: "/usr/bin/paplay" if name == "paplay" else None)
    result = os_control.play_sound("notify")
    assert result["status"] == "completed"
    assert popens[-1].argv[0] == "/usr/bin/paplay"

    monkeypatch.setattr(os_control.shutil, "which", lambda name: None)
    assert os_control.play_sound("chime")["status"] == "error"


def test_wake_lock_suppresses_sounds_and_dispatch(monkeypatch, tmp_path):
    write_lock(tmp_path)
    monkeypatch.setattr(os_control.shutil, "which", lambda name: "/usr/bin/pw-play")
    called = []
    monkeypatch.setattr(os_control.subprocess, "Popen",
                        lambda *a, **k: called.append((a, k)))
    suppressed = os_control.play_sound("alarm")
    assert suppressed["status"] == "skipped" and suppressed["verified"] is False
    assert "wake lock" in suppressed["message"].lower()
    assert called == []

    result = os_control.dispatch({"action": "volume"})
    assert result["status"] == "skipped" and result["verified"] is False
    assert "locked" in result["message"].lower()
    assert os_control.stop_sounds()["status"] == "completed"


def test_wifi_list_parse_untrusted_sanitized_and_enrich(monkeypatch):
    raw = (
        "\n"
        "yes:Home\\:Net:82:WPA2\n"
        "no:Cafe\x1b[31m\u202eEvil:45:WPA2\n"
        "no:Home:Net:40:WPA2\n"
        "no::99:--\n"
        "bad line\n"
    )
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return proc(raw)

    monkeypatch.setattr(os_control, "_run", fake_run)
    receipt = os_control.wifi_list()
    assert receipt["status"] == "completed" and receipt["verified"] is True
    assert receipt["untrusted_content"] is True
    assert receipt["data"]["untrusted_content"] is True
    networks = receipt["data"]["networks"]
    assert receipt["data"]["count"] == 3
    assert [n["ssid"] for n in networks] == ["Home:Net", "Cafe Evil", "Home"]
    assert all(n["untrusted_content"] is True for n in networks)
    assert networks[0]["active"] is True and networks[0]["signal"] == 82
    assert "\x1b" not in json.dumps(receipt) and "\u202e" not in json.dumps(receipt)
    assert calls == [["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,SECURITY",
                      "device", "wifi", "list"]]

    monkeypatch.setattr(os_control.shutil, "which",
                        lambda name: "/usr/bin/iw" if name == "iw" else None)
    monkeypatch.setattr(os_control, "_run", lambda argv, **k: proc(
        "phy#0\n\tInterface wlan0\n\t\ttype managed\n\t\tssid Café\u202e\n" if argv[0] == "iw"
        else raw))
    enriched = os_control.wifi_list(enrich=True)
    assert enriched["data"]["iw"]["available"] is True
    iface = enriched["data"]["iw"]["interfaces"][0]
    assert iface["interface"] == "wlan0" and iface["type"] == "managed"
    assert iface["untrusted_content"] is True
    assert "\u202e" not in iface["ssid"]
    assert enriched["untrusted_content"] is True

    failed = os_control.wifi_list() if False else None
    monkeypatch.setattr(os_control, "_run", lambda argv, **k: proc("", "radio off", 10))
    failed = os_control.wifi_list()
    assert failed["status"] == "error" and failed["verified"] is False


def test_wifi_status_connect_disconnect_and_monitor_refusal(monkeypatch):
    status_output = (
        "wlan0:wifi:connected:HomeNet\n"
        "lo:loopback:connected (externally):lo\n"
    )
    monkeypatch.setattr(os_control, "_run", lambda argv, **k: proc(status_output))
    status = os_control.wifi_status()
    assert status["status"] == "completed" and status["verified"] is True
    assert status["untrusted_content"] is True
    wifi = status["data"]["wifi"][0]
    assert wifi["connection"] == "HomeNet" and wifi["untrusted_content"] is True

    # Connect requires active-connection verification and never leaks the password.
    calls = []

    def connect_run(argv, **kwargs):
        calls.append(list(argv))
        if argv[:3] == ["nmcli", "device", "wifi"] and argv[3] == "connect":
            return proc("Device 'wlan0' successfully activated with 'uuid'.")
        if "status" in argv:
            return proc("wlan0:wifi:connected:HomeNet\n")
        raise AssertionError(argv)

    monkeypatch.setattr(os_control, "_run", connect_run)
    secret = "super-secret-pass"
    connected = os_control.wifi_connect("HomeNet", secret)
    assert connected["status"] == "completed" and connected["verified"] is True
    assert connected["data"]["password_used"] is True
    assert connected["data"]["active_connection"] == "HomeNet"
    assert connected["untrusted_content"] is True
    assert secret not in json.dumps(connected)
    assert ["nmcli", "device", "wifi", "connect", "HomeNet", "password", secret] in calls

    # A command that exits zero but does not confirm a connection is an error.
    def unverified_run(argv, **kwargs):
        if argv[:3] == ["nmcli", "device", "wifi"]:
            return proc("")
        return proc("wlan0:wifi:disconnected:\n")

    monkeypatch.setattr(os_control, "_run", unverified_run)
    failed = os_control.wifi_connect("HomeNet")
    assert failed["status"] == "error" and failed["verified"] is False
    assert failed["data"]["password_used"] is False
    for bad in ("", "x" * 121):
        assert os_control.wifi_connect(bad)["status"] == "error"
    assert os_control.wifi_connect("HomeNet", 123)["status"] == "error"
    assert os_control.wifi_connect("HomeNet", "p" * 129)["status"] == "error"

    # Disconnect verifies the interface is no longer connected.
    calls = []

    def disconnect_run(argv, **kwargs):
        calls.append(list(argv))
        if "status" in argv:
            if len(calls) == 1:
                return proc("wlan0:wifi:connected:HomeNet\n")
            return proc("wlan0:wifi:disconnected:\n")
        if argv[:3] == ["nmcli", "device", "disconnect"]:
            return proc("Device 'wlan0' successfully disconnected.")
        raise AssertionError(argv)

    monkeypatch.setattr(os_control, "_run", disconnect_run)
    disconnected = os_control.wifi_disconnect()
    assert disconnected["status"] == "completed" and disconnected["verified"] is True
    assert disconnected["data"]["disconnected"] is True
    assert ["nmcli", "device", "disconnect", "wlan0"] in calls

    def still_connected(argv, **kwargs):
        if argv[:3] == ["nmcli", "device", "disconnect"]:
            return proc("")
        return proc("wlan0:wifi:connected:HomeNet\n")

    monkeypatch.setattr(os_control, "_run", still_connected)
    stuck = os_control.wifi_disconnect()
    assert stuck["status"] == "error" and stuck["verified"] is False

    def no_wifi(argv, **kwargs):
        return proc("eth0:ethernet:connected:Wired\n")

    monkeypatch.setattr(os_control, "_run", no_wifi)
    assert os_control.wifi_disconnect()["status"] == "error"

    # Monitor mode is refused without running any command.
    ran = []
    monkeypatch.setattr(os_control, "_run", lambda *a, **k: ran.append(a) or proc(""))
    for args in ({"action": "wifi", "value": "monitor"},
                 {"action": "wifi_monitor"},
                 {"action": "bluetooth", "value": "monitor mode"}):
        refused = os_control.dispatch(args)
        assert refused["status"] == "error" and refused["verified"] is False
        assert refused["data"]["execution_started"] is False
    assert ran == []


def test_bluetooth_parsing_list_scan_and_untrusted(monkeypatch):
    devices = os_control.parse_bluetooth_devices(
        "Device AA:BB:CC:DD:EE:FF Headset\x1b[31m\n"
        "Device aa:bb:cc:dd:ee:ff duplicate\n"
        "Device 11:22:33:44:55:66 Speaker\u202e\n"
        "Device not-a-mac Nope\n"
        "garbage\n")
    assert len(devices) == 2
    assert devices[0] == {"address": "AA:BB:CC:DD:EE:FF", "name": "Headset",
                          "untrusted_content": True}
    assert devices[1]["address"] == "11:22:33:44:55:66"
    assert "\u202e" not in devices[1]["name"]
    assert os_control.parse_bluetooth_devices("Device AA:BB:CC:DD:EE:FF A\nDevice 11:22:33:44:55:66 B", limit=1)[0]["name"] == "A"

    monkeypatch.setattr(os_control, "_run", lambda argv, **k: proc(
        "Device AA:BB:CC:DD:EE:FF Headset\n"))
    listed = os_control.bluetooth_list()
    assert listed["status"] == "completed" and listed["verified"] is True
    assert listed["data"]["count"] == 1 and listed["untrusted_content"] is True
    assert listed["data"]["devices"][0]["untrusted_content"] is True

    calls = []

    def scan_run(argv, **kwargs):
        calls.append(list(argv))
        if argv[:2] == ["bluetoothctl", "--timeout"]:
            return proc("Discovery started")
        if argv == ["bluetoothctl", "devices"]:
            return proc("Device AA:BB:CC:DD:EE:FF Headset\n")
        raise AssertionError(argv)

    monkeypatch.setattr(os_control, "_run", scan_run)
    monkeypatch.setattr(os_control.importlib.util, "find_spec", lambda name: None)
    scanned = os_control.dispatch({"action": "bluetooth", "value": "scan", "seconds": 99})
    assert scanned["status"] == "completed" and scanned["verified"] is True
    assert calls[0] == ["bluetoothctl", "--timeout", "15", "scan", "on"]
    assert calls[1] == ["bluetoothctl", "devices"]

    monkeypatch.setattr(os_control, "_run", lambda argv, **k: proc("", "No default controller", 1))
    assert os_control.bluetooth_list()["status"] == "error"


def test_notifications_wrapper_send_and_dispatch_validation(monkeypatch):
    monkeypatch.setattr("desktop.notifications.get_latest_notifications",
                        lambda limit=5, app_filter=None: [
                            {"summary": "Ping", "body": "Hello",
                             "untrusted_content": True}][:limit])
    receipt = os_control.dispatch({"action": "notifications", "limit": 99})
    assert receipt["status"] == "completed" and receipt["verified"] is True
    assert receipt["untrusted_content"] is True
    assert receipt["data"]["count"] == 1

    calls = []
    monkeypatch.setattr(os_control, "_run", lambda argv, **k: (
        calls.append(list(argv)) or proc("")))
    sent = os_control.dispatch({"action": "notify", "value": "Build done\u202e"})
    assert sent["status"] == "completed" and sent["verified"] is True
    assert calls == [["notify-send", "--app-name", "Starlight", "Starlight", "Build done"]]
    assert os_control.dispatch({"action": "notify", "value": " \x1b "})["status"] == "error"

    monkeypatch.setattr(os_control, "_run", lambda argv, **k: proc("", "no dbus", 1))
    failed = os_control.send_notification("hello")
    assert failed["status"] == "error" and failed["verified"] is False

    # Strict mute and wait handling: only real booleans are accepted.
    assert os_control.dispatch({"action": "mute", "muted": "yes"})["status"] == "error"
    ran = []
    monkeypatch.setattr(os_control, "play_sound",
                        lambda cue, wait=False: ran.append((cue, wait)) or {
                            "status": "completed", "verified": True, "data": {}})
    os_control.dispatch({"action": "sound", "value": "chime", "wait": "yes"})
    assert ran == [("chime", False)]
    os_control.dispatch({"action": "sound", "value": "chime", "wait": True})
    assert ran[-1] == ("chime", True)

    assert os_control.dispatch("not-a-dict")["status"] == "error"
    assert os_control.dispatch({"action": "unknown"})["status"] == "error"

    # Status reports readable components and an overall error only when none read.
    monkeypatch.setattr(os_control, "get_volume", lambda: {
        "status": "completed", "verified": True, "data": {"percent": 50.0}})
    monkeypatch.setattr(os_control, "get_brightness", lambda: {
        "status": "error", "verified": False, "data": {}, "error": "no device"})
    monkeypatch.setattr(os_control, "wallpaper_backend", lambda: "awww")
    ok = os_control.status()
    assert ok["status"] == "completed" and ok["verified"] is True
    assert ok["data"]["volume_ok"] is True and ok["data"]["brightness_ok"] is False

    monkeypatch.setattr(os_control, "get_volume", lambda: {
        "status": "error", "verified": False, "data": {}, "error": "no sink"})
    broken = os_control.status()
    assert broken["status"] == "error" and broken["verified"] is False
    assert "no sink" in broken["error"]
