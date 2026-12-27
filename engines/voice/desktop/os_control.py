"""CPU-only Linux desktop control helpers for the local voice agent.

Every operation shells out to a bounded, fixed argv (never ``shell=True``) or
uses a bounded Python API.  Receipts are explicit about what was actually
observed: ``status``, ``verified``, structured ``data`` and, on failure, a
clear ``error``.  No operation loads a model or touches the GPU.

External text (Wi-Fi SSIDs, Bluetooth names, notification text) is untrusted
input and is returned tagged with ``untrusted_content: true`` after
sanitization.  It is never persisted to long-term memory here.
"""
from __future__ import annotations

import csv
import importlib.util
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import threading
import time
import wave

ROOT = Path(__file__).resolve().parents[3]
SFX_DIR = ROOT / "data" / "sfx"
TIMEOUT = 5.0
MAX_TEXT = 240
_MAC = re.compile(r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
_CUE_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_PERCENT = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*%?\s*$")
_VOLUME = re.compile(r"Volume:\s*([0-9]+(?:\.[0-9]+)?)(?:\s+\[(MUTED)\])?", re.I)
_WALLPAPER = re.compile(r"currently displaying:\s*image:\s*(\S+)", re.I)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]")

CUE_DURATIONS = {
    "alarm": 1.20,
    "chime": 0.55,
    "notify": 0.35,
    "success": 0.40,
    "error": 0.45,
    "wake": 0.45,
    "sleep": 0.32,
    "cat_meow": 0.40,
    "cat_purr": 0.38,
}
_ALARM_LOCK = threading.Lock()
_ACTIVE_PLAYERS = set()


def _sanitize(text, limit=MAX_TEXT):
    value = str(text if text is not None else "")
    value = _ANSI.sub("", value)
    value = _CONTROL.sub(" ", value)
    value = " ".join(value.replace("\r", "\n").split())
    if len(value) > limit:
        value = value[: max(0, limit - 1)].rstrip() + "…"
    return value


def _receipt(status, verified, data=None, *, message=None, error=None, **extra):
    out = {
        "status": status,
        "verified": bool(verified),
        "data": data if isinstance(data, dict) else {},
    }
    if error is not None:
        out["error"] = _sanitize(error, 360)
    if message is not None:
        out["message"] = _sanitize(message, 360)
    for key, value in extra.items():
        if key not in out:
            out[key] = value
    if out["status"] == "error" and not out.get("error"):
        out["error"] = out.get("message") or "Desktop operation failed."
    return out


def _run(argv, timeout=TIMEOUT):
    try:
        return subprocess.run(list(argv), capture_output=True, text=True,
                              timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required command not found: {argv[0]}") from exc
    except PermissionError as exc:
        raise RuntimeError(f"Permission denied running {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{argv[0]} timed out after {timeout:g}s") from exc
    except OSError as exc:
        raise RuntimeError(f"Could not run {argv[0]}: {exc}") from exc


def _command_error(name, proc):
    detail = (proc.stderr or proc.stdout or "").strip()
    detail = _sanitize(detail, 220)
    return f"{name} failed (exit {proc.returncode})" + (f": {detail}" if detail else ".")


# ── audio volume / mute ─────────────────────────────────────────
def parse_volume_output(text):
    """Parse ``wpctl get-volume`` output into a normalized observation."""
    match = _VOLUME.search(str(text or ""))
    if not match:
        return None
    raw = float(match.group(1))
    return {"raw": raw, "percent": round(raw * 100.0, 1),
            "muted": bool(match.group(2))}


def get_volume():
    try:
        proc = _run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], timeout=3.0)
    except RuntimeError as exc:
        return _receipt("error", False, {"sink": "@DEFAULT_AUDIO_SINK@"}, error=str(exc))
    if proc.returncode != 0:
        return _receipt("error", False, {"sink": "@DEFAULT_AUDIO_SINK@"},
                        error=_command_error("wpctl", proc))
    parsed = parse_volume_output(proc.stdout)
    if parsed is None:
        return _receipt("error", False,
                        {"sink": "@DEFAULT_AUDIO_SINK@",
                         "stdout": _sanitize(proc.stdout, 120)},
                        error="Could not parse wpctl volume output.")
    data = {"sink": "@DEFAULT_AUDIO_SINK@", **parsed}
    return _receipt("completed", True, data,
                    message=f"Volume is {parsed['percent']:.0f}%"
                            + (" and muted." if parsed["muted"] else "."))


def _bounded_percent(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Volume or brightness percent must be a number from 0 to 100.")
    if not math.isfinite(float(value)):
        raise ValueError("Percent must be finite.")
    return max(0.0, min(100.0, float(value)))


def set_volume(percent):
    try:
        target = _bounded_percent(percent)
    except ValueError as exc:
        return _receipt("error", False, {"requested_percent": percent}, error=str(exc))
    before = get_volume()
    target_raw = round(target / 100.0, 4)
    try:
        proc = _run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{target_raw:.4f}"],
                    timeout=3.0)
    except RuntimeError as exc:
        return _receipt("error", False, {"sink": "@DEFAULT_AUDIO_SINK@"}, error=str(exc))
    if proc.returncode != 0:
        return _receipt("error", False, {"sink": "@DEFAULT_AUDIO_SINK@"},
                        error=_command_error("wpctl", proc))
    after = get_volume()
    if after.get("status") != "completed":
        return _receipt("error", False,
                        {"sink": "@DEFAULT_AUDIO_SINK@",
                         "requested_percent": target,
                         "before": before.get("data", {}),
                         "readback_error": after.get("error")},
                        error="Volume was requested but could not be read back.")
    observed = float(after["data"]["percent"])
    matched = abs(observed - target) <= 1.0
    data = {"sink": "@DEFAULT_AUDIO_SINK@", "requested_percent": target,
            "percent": observed, "muted": after["data"]["muted"],
            "before_percent": before.get("data", {}).get("percent")}
    if not matched:
        return _receipt("error", False, data,
                        error=f"Volume readback was {observed:.0f}%, not {target:.0f}%.")
    return _receipt("completed", True, data,
                    message=f"Volume set to {observed:.0f}%.")


def adjust_volume(delta):
    current = get_volume()
    if current.get("status") != "completed":
        return current
    try:
        delta_value = float(delta)
        if not math.isfinite(delta_value):
            raise ValueError
    except (TypeError, ValueError):
        return _receipt("error", False, {}, error="Volume adjustment must be a number.")
    target = max(0.0, min(100.0, float(current["data"]["percent"]) + delta_value))
    return set_volume(round(target))


def set_mute(muted=True):
    if type(muted) is not bool:
        return _receipt("error", False, {}, error="Muted must be true or false.")
    try:
        proc = _run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if muted else "0"],
                    timeout=3.0)
    except RuntimeError as exc:
        return _receipt("error", False, {"muted": muted}, error=str(exc))
    if proc.returncode != 0:
        return _receipt("error", False, {"muted": muted},
                        error=_command_error("wpctl", proc))
    after = get_volume()
    if after.get("status") != "completed":
        return _receipt("error", False, {"requested_muted": muted},
                        error="Mute was requested but could not be read back.")
    observed = bool(after["data"]["muted"])
    data = {"muted": observed, "requested_muted": muted,
            "percent": after["data"]["percent"]}
    if observed != muted:
        return _receipt("error", False, data,
                        error="Mute readback did not match the request.")
    return _receipt("completed", True, data,
                    message="Audio muted." if muted else "Audio unmuted.")


def mute(muted=True):
    return set_mute(muted)


# ── brightness ──────────────────────────────────────────────────
def parse_brightness_info(text):
    """Parse ``brightnessctl -m info`` CSV, choosing the first device row."""
    lines = [line for line in str(text or "").splitlines() if line.strip()]
    for line in lines:
        try:
            row = next(csv.reader([line]))
        except csv.Error:
            continue
        if len(row) < 5:
            continue
        device, device_class, current, percent, maximum = row[:5]
        match = _PERCENT.match(percent)
        if not match:
            continue
        try:
            current_i, max_i = int(current), int(maximum)
        except ValueError:
            continue
        pct = float(match.group(1))
        return {"device": _sanitize(device, 80), "class": _sanitize(device_class, 40),
                "current": current_i, "max": max_i, "percent": round(pct, 1)}
    return None


def get_brightness():
    try:
        proc = _run(["brightnessctl", "-m", "info"], timeout=3.0)
    except RuntimeError as exc:
        return _receipt("error", False, {}, error=str(exc))
    if proc.returncode != 0:
        return _receipt("error", False, {}, error=_command_error("brightnessctl", proc))
    parsed = parse_brightness_info(proc.stdout)
    if parsed is None:
        return _receipt("error", False, {"stdout": _sanitize(proc.stdout, 120)},
                        error="Could not parse brightnessctl output.")
    return _receipt("completed", True, parsed,
                    message=f"Brightness is {parsed['percent']:.0f}%.")


def set_brightness(percent):
    try:
        target = _bounded_percent(percent)
    except ValueError as exc:
        return _receipt("error", False, {"requested_percent": percent}, error=str(exc))
    before = get_brightness()
    try:
        proc = _run(["brightnessctl", "set", f"{int(round(target))}%"], timeout=3.0)
    except RuntimeError as exc:
        return _receipt("error", False, {}, error=str(exc))
    if proc.returncode != 0:
        return _receipt("error", False, {},
                        error=_command_error("brightnessctl", proc))
    after = get_brightness()
    if after.get("status") != "completed":
        return _receipt("error", False, {"requested_percent": target},
                        error="Brightness was requested but could not be read back.")
    observed = float(after["data"]["percent"])
    data = {**after["data"], "requested_percent": target,
            "before_percent": before.get("data", {}).get("percent")}
    if abs(observed - target) > 1.5:
        return _receipt("error", False, data,
                        error=f"Brightness readback was {observed:.0f}%, not {target:.0f}%.")
    return _receipt("completed", True, data,
                    message=f"Brightness set to {observed:.0f}%.")


# ── wallpaper ───────────────────────────────────────────────────
_WALLPAPER_BACKENDS = ("awww", "swww", "hyprpaper")


def wallpaper_backend():
    for name in _WALLPAPER_BACKENDS:
        if shutil.which(name):
            return name
    return None


def _parse_wallpaper_query(text):
    match = _WALLPAPER.search(str(text or ""))
    if match:
        return _sanitize(match.group(1), 300)
    stripped = str(text or "").strip()
    return _sanitize(stripped[:300], 300) if stripped else ""


def get_wallpaper():
    backend = wallpaper_backend()
    if backend is None:
        return _receipt("error", False, {"backend": None},
                        error="No supported wallpaper daemon found (awww, swww, hyprpaper).")
    if backend in ("awww", "swww"):
        try:
            proc = _run([backend, "query"], timeout=3.0)
        except RuntimeError as exc:
            return _receipt("error", False, {"backend": backend}, error=str(exc))
        if proc.returncode != 0:
            return _receipt("error", False, {"backend": backend},
                            error=_command_error(backend, proc))
        current = _parse_wallpaper_query(proc.stdout)
        return _receipt("completed", True,
                        {"backend": backend, "wallpaper": current},
                        message=f"Current wallpaper: {current}")
    try:
        proc = _run([backend, "listloaded"], timeout=3.0)
    except RuntimeError as exc:
        return _receipt("error", False, {"backend": backend}, error=str(exc))
    if proc.returncode != 0:
        return _receipt("error", False, {"backend": backend},
                        error=_command_error(backend, proc))
    loaded = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    return _receipt("completed", True,
                    {"backend": backend, "wallpapers": [_sanitize(x, 300) for x in loaded[:8]]},
                    message="Wallpaper state read.")


def set_wallpaper(path):
    if not isinstance(path, str) or not path.strip():
        return _receipt("error", False, {}, error="Wallpaper requires a local image path.")
    value = path.strip()
    if "\x00" in value or "\n" in value or "\r" in value or len(value) > 600:
        return _receipt("error", False, {}, error="Invalid wallpaper path.")
    backend = wallpaper_backend()
    if backend is None:
        return _receipt("error", False, {"backend": None},
                        error="No supported wallpaper daemon found (awww, swww, hyprpaper).")
    if backend in ("awww", "swww"):
        try:
            proc = _run([backend, "img", value], timeout=8.0)
        except RuntimeError as exc:
            return _receipt("error", False, {"backend": backend}, error=str(exc))
        if proc.returncode != 0:
            return _receipt("error", False, {"backend": backend},
                            error=_command_error(backend, proc))
        try:
            query = _run([backend, "query"], timeout=3.0)
        except RuntimeError as exc:
            return _receipt("error", False, {"backend": backend, "wallpaper": value},
                            error=f"Wallpaper command ran but query failed: {exc}")
        if query.returncode != 0:
            return _receipt("error", False, {"backend": backend, "wallpaper": value},
                            error=_command_error(backend, query))
        observed = _parse_wallpaper_query(query.stdout)
        matched = bool(observed) and (observed == value or Path(observed).name == Path(value).name)
        data = {"backend": backend, "wallpaper": value, "observed": observed}
        if not matched:
            return _receipt("error", False, data,
                            error="Wallpaper query did not confirm the requested image.")
        return _receipt("completed", True, data, message="Wallpaper changed and verified.")
    # hyprpaper CLI: preload then bind wallpaper, verify via listloaded.
    try:
        preload = _run([backend, "preload", value], timeout=8.0)
        if preload.returncode != 0:
            return _receipt("error", False, {"backend": backend},
                            error=_command_error(backend, preload))
        applied = _run([backend, "wallpaper", f",{value}"], timeout=8.0)
    except RuntimeError as exc:
        return _receipt("error", False, {"backend": backend}, error=str(exc))
    if applied.returncode != 0:
        return _receipt("error", False, {"backend": backend},
                        error=_command_error(backend, applied))
    try:
        listed = _run([backend, "listloaded"], timeout=3.0)
    except RuntimeError as exc:
        return _receipt("error", False, {"backend": backend, "wallpaper": value},
                        error=f"Wallpaper applied but verification failed: {exc}")
    matched = listed.returncode == 0 and value in listed.stdout
    data = {"backend": backend, "wallpaper": value, "verified_query": matched}
    if not matched:
        return _receipt("error", False, data,
                        error="hyprpaper did not list the requested wallpaper.")
    return _receipt("completed", True, data, message="Wallpaper changed and verified.")


# ── procedural audio cues ───────────────────────────────────────
def _synthesize_cue(name, path):
    duration = CUE_DURATIONS.get(name, 0.45)
    rate = 48000
    count = int(rate * duration)
    samples = bytearray()
    for i in range(count):
        t = i / rate
        x = i / max(1, count)
        if name == "alarm":
            # Pulsed two-tone alarm envelope with silence gaps.
            pulse = 0.5 + 0.5 * math.sin(2 * math.pi * 4.0 * t)
            freq = 880.0 if int(t * 6) % 2 == 0 else 660.0
            gain = (0.55 if pulse > 0.35 else 0.0) * math.sin(math.pi * x) ** 0.6
        elif name in ("cat_meow", "cat_purr", "sleep"):
            if name == "cat_meow":
                freq = 475 + 120 * math.sin(math.pi * x) - 110 * x
                gain = math.sin(math.pi * x) ** 2
            elif name == "cat_purr":
                freq = 98.0
                gain = math.sin(math.pi * x) ** 2 * (0.6 + 0.4 * math.sin(2 * math.pi * 23 * t))
            else:
                freq = 690.0 if x < 0.5 else 460.0
                gain = math.sin(math.pi * x) ** 2 * 0.65
        elif name == "chime":
            freq = 660.0 + 220.0 * math.sin(math.pi * x)
            gain = math.sin(math.pi * x) ** 2
        elif name == "notify":
            freq = 740.0 if x < 0.55 else 988.0
            gain = math.sin(math.pi * x) ** 2 * 0.7
        elif name == "error":
            freq = 330.0 - 80.0 * x
            gain = math.sin(math.pi * x) ** 2 * 0.8
        else:
            freq = 584.0 if x < 0.47 else 878.0
            gain = math.sin(math.pi * x) ** 2 * 0.7
        sample = int(4300 * gain * math.sin(2 * math.pi * freq * t))
        samples.extend(struct.pack("<h", max(-32768, min(32767, sample))))
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
    with wave.open(str(temporary), "wb") as output:
        output.setparams((1, 2, rate, count, "NONE", ""))
        output.writeframes(samples)
    os.replace(temporary, path)
    return path


def ensure_cue(name):
    if not isinstance(name, str) or not _CUE_NAME.match(name.strip().lower()):
        raise ValueError("Cue name must be a short lowercase identifier.")
    cue = name.strip().lower()
    directory = SFX_DIR
    path = directory / f"{cue}.wav"
    if not path.is_file() or path.stat().st_size < 44:
        _synthesize_cue(cue, path)
    return path


def play_sound(cue="chime", *, wait=False):
    from control_state import locked_on_disk
    if locked_on_disk():
        return _receipt("skipped", False, {}, message="Sound suppressed by wake lock.")
    if isinstance(cue, str) and (cue.lower().endswith(".mp3") or ".mp3" in cue.lower()):
        return _receipt("error", False, {"cue": _sanitize(cue, 60)},
                        error="MP3 cues are not supported; only local WAV cues are allowed.")
    if not isinstance(cue, str) or not _CUE_NAME.match(cue.strip().lower()):
        return _receipt("error", False, {"cue": _sanitize(cue, 60)},
                        error="Cue must be a short cue name such as alarm, chime or notify.")
    cue_name = cue.strip().lower()
    try:
        path = ensure_cue(cue_name)
    except (OSError, ValueError) as exc:
        return _receipt("error", False, {"cue": cue_name},
                        error=f"Could not prepare sound cue: {exc}")
    player = shutil.which("pw-play")
    if player:
        argv = [player, str(path)]
    else:
        player = shutil.which("paplay")
        if not player:
            return _receipt("error", False, {"cue": cue_name, "path": str(path)},
                            error="No audio cue player found (pw-play or paplay).")
        argv = [player, str(path)]
    env = dict(os.environ)
    if Path(player).name.startswith("pw-play"):
        env["PIPEWIRE_LATENCY"] = "128/48000"
    try:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   env=env, shell=False)
    except (OSError, ValueError) as exc:
        return _receipt("error", False, {"cue": cue_name, "player": player},
                        error=f"Could not start audio player: {exc}")

    def reap():
        try:
            process.wait(timeout=5)
        except Exception:
            try:
                process.terminate()
            except Exception:
                pass
        finally:
            with _ALARM_LOCK:
                _ACTIVE_PLAYERS.discard(process)

    with _ALARM_LOCK:
        _ACTIVE_PLAYERS.add(process)
        # A lock could have been taken while preparing the WAV/player.
        if locked_on_disk() and process.poll() is None:
            process.terminate()
    if wait:
        reap()
    else:
        threading.Thread(target=reap, name="starlight-sfx-reap", daemon=True).start()
    return _receipt("completed", True,
                    {"cue": cue_name, "player": player, "path": str(path),
                     "pid": getattr(process, "pid", None), "non_blocking": not wait},
                    message=f"Playing the {cue_name} cue.")


def stop_sounds():
    with _ALARM_LOCK:
        players = list(_ACTIVE_PLAYERS)
    for process in players:
        try:
            if process.poll() is None:
                process.terminate()
        except Exception:
            pass
    return _receipt("completed", True, {"stopped": len(players)},
                    message="Stopped active sound cues.")


# ── Wi-Fi ───────────────────────────────────────────────────────
def _split_terse(line):
    fields, current, escaped = [], [], False
    for char in str(line):
        if escaped:
            current.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == ":":
            fields.append("".join(current))
            current = []
        else:
            current.append(char)
    fields.append("".join(current))
    return fields


def wifi_interfaces():
    """Read-only `iw dev` summary used only when explicitly requested."""
    if not shutil.which("iw"):
        return {"available": False, "error": "iw not installed", "interfaces": []}
    try:
        proc = _run(["iw", "dev"], timeout=3.0)
    except RuntimeError as exc:
        return {"available": False, "error": str(exc), "interfaces": []}
    if proc.returncode != 0:
        return {"available": False, "error": _command_error("iw", proc), "interfaces": []}
    interfaces = []
    current = None
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("Interface "):
            current = {"interface": _sanitize(stripped.split(" ", 1)[1], 40)}
            interfaces.append(current)
        elif current is not None:
            if stripped.startswith("type "):
                current["type"] = _sanitize(stripped.split(" ", 1)[1], 30)
            elif stripped.startswith("ssid "):
                current["ssid"] = _sanitize(stripped.split(" ", 1)[1], 120)
                current["untrusted_content"] = True
    return {"available": True, "interfaces": interfaces, "untrusted_content": bool(
        any("ssid" in item for item in interfaces))}


def wifi_list(enrich=False):
    try:
        proc = _run(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,SECURITY",
                     "device", "wifi", "list"], timeout=6.0)
    except RuntimeError as exc:
        return _receipt("error", False, {"untrusted_content": True}, error=str(exc))
    if proc.returncode != 0:
        return _receipt("error", False, {"untrusted_content": True},
                        error=_command_error("nmcli", proc))
    networks = []
    seen = set()
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        fields = _split_terse(line)
        if len(fields) < 4:
            continue
        active, ssid_raw, signal_raw, security_raw = fields[:4]
        ssid = _sanitize(ssid_raw, 120)
        if not ssid:
            continue
        key = (ssid, active.strip().lower(), security_raw)
        if key in seen:
            continue
        seen.add(key)
        try:
            signal = int(signal_raw)
        except ValueError:
            signal = None
        networks.append({
            "ssid": ssid,
            "active": active.strip().lower() in ("yes", "true", "1"),
            "signal": signal,
            "security": _sanitize(security_raw or "--", 40),
            "untrusted_content": True,
        })
    networks.sort(key=lambda n: (not n["active"], -(n["signal"] or 0)))
    data = {"networks": networks[:40], "count": len(networks),
            "untrusted_content": True}
    if enrich:
        data["iw"] = wifi_interfaces()
        data["untrusted_content"] = True
    return _receipt("completed", True, data,
                    message=f"Found {len(networks)} Wi-Fi network(s).",
                    untrusted_content=True)


def _state_connected(state):
    lowered = str(state or "").strip().lower()
    return "connected" in lowered and "disconnected" not in lowered


def wifi_status(enrich=False):
    try:
        proc = _run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION",
                     "device", "status"], timeout=5.0)
    except RuntimeError as exc:
        return _receipt("error", False, {}, error=str(exc))
    if proc.returncode != 0:
        return _receipt("error", False, {}, error=_command_error("nmcli", proc))
    devices = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        fields = _split_terse(line)
        if len(fields) < 4:
            continue
        device, kind, state, connection = fields[:4]
        entry = {
            "device": _sanitize(device, 40),
            "type": _sanitize(kind, 30),
            "state": _sanitize(state, 60),
            "connection": _sanitize(connection, 120),
        }
        if kind == "wifi" and connection:
            entry["untrusted_content"] = True
        devices.append(entry)
    wifi = [d for d in devices if d["type"] == "wifi"]
    untrusted = any(d.get("untrusted_content") for d in wifi)
    data = {"wifi": wifi, "devices": devices[:20], "untrusted_content": untrusted}
    if enrich:
        data["iw"] = wifi_interfaces()
        data["untrusted_content"] = True
        untrusted = True
    receipt = _receipt("completed", True, data, message="Network status read.")
    if untrusted:
        receipt["untrusted_content"] = True
    return receipt


def _wifi_refuse_monitor():
    return _receipt("error", False,
                    {"supported": False, "action": "wifi_monitor",
                     "execution_started": False},
                    error="Wi-Fi monitor mode changes are not supported.")


def wifi_connect(ssid, password=None):
    if not isinstance(ssid, str) or not ssid.strip() or len(ssid) > 120:
        return _receipt("error", False, {}, error="A Wi-Fi SSID is required.")
    if password is not None and not isinstance(password, str):
        return _receipt("error", False, {"ssid": _sanitize(ssid, 120)},
                        error="Wi-Fi password must be text.")
    if isinstance(password, str) and len(password) > 128:
        return _receipt("error", False, {"ssid": _sanitize(ssid, 120)},
                        error="Wi-Fi password is too long.")
    ssid_value = ssid.strip()
    try:
        if password:
            proc = _run(["nmcli", "device", "wifi", "connect", ssid_value,
                         "password", password], timeout=20.0)
        else:
            proc = _run(["nmcli", "device", "wifi", "connect", ssid_value], timeout=20.0)
    except RuntimeError as exc:
        return _receipt("error", False, {"ssid": _sanitize(ssid_value, 120)},
                        error=str(exc))
    if proc.returncode != 0:
        return _receipt("error", False, {"ssid": _sanitize(ssid_value, 120)},
                        error=_command_error("nmcli", proc))
    output_ok = "successfully activated" in (proc.stdout or "").lower()
    verified = False
    connection = None
    try:
        check = _run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION",
                      "device", "status"], timeout=5.0)
        if check.returncode == 0:
            for line in check.stdout.splitlines():
                fields = _split_terse(line)
                if len(fields) >= 4 and fields[1] == "wifi":
                    connection = _sanitize(fields[3], 120)
                    if fields[3] == ssid_value and "connected" in fields[2].lower():
                        verified = True
    except RuntimeError:
        pass
    if not verified and output_ok:
        verified = True
    data = {"ssid": _sanitize(ssid_value, 120),
            "password_used": bool(password),
            "active_connection": connection, "untrusted_content": True}
    if not verified:
        return _receipt("error", False, data,
                        error="Wi-Fi connect command did not confirm an active connection.",
                        untrusted_content=True)
    return _receipt("completed", True, data,
                    message=f"Connected to {_sanitize(ssid_value, 80)}.",
                    untrusted_content=True)


def wifi_disconnect():
    try:
        status = wifi_status()
        if status.get("status") != "completed":
            return status
        devices = [_run_device for _run_device in status.get("data", {}).get("devices", [])
                   if _run_device.get("type") == "wifi"]
        connected = next((d for d in devices if _state_connected(d.get("state"))), None)
        if connected is None:
            return _receipt("error", False, {"wifi": devices},
                            error="No active Wi-Fi connection to disconnect.")
        device = connected["device"]
        proc = _run(["nmcli", "device", "disconnect", device], timeout=8.0)
    except RuntimeError as exc:
        return _receipt("error", False, {}, error=str(exc))
    if proc.returncode != 0:
        return _receipt("error", False, {"device": device},
                        error=_command_error("nmcli", proc))
    try:
        verify = _run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION",
                       "device", "status"], timeout=5.0)
        still = False
        if verify.returncode == 0:
            for line in verify.stdout.splitlines():
                fields = _split_terse(line)
                if (len(fields) >= 4 and fields[0] == device and fields[1] == "wifi"
                        and _state_connected(fields[2]) and fields[3]):
                    still = True
    except RuntimeError:
        still = True
    data = {"device": _sanitize(device, 40), "disconnected": not still}
    if still:
        return _receipt("error", False, data,
                        error="Wi-Fi interface still reports an active connection.")
    return _receipt("completed", True, data, message="Wi-Fi disconnected.")


# ── Bluetooth ───────────────────────────────────────────────────
def parse_bluetooth_devices(text, limit=60):
    devices = []
    seen = set()
    for line in str(text or "").splitlines():
        parts = line.strip().split(" ", 2)
        if len(parts) < 2 or parts[0] != "Device":
            continue
        address = parts[1].strip()
        if not _MAC.match(address):
            continue
        upper = address.upper()
        if upper in seen:
            continue
        seen.add(upper)
        name = _sanitize(parts[2] if len(parts) > 2 else "Unknown device", 80)
        devices.append({"address": upper, "name": name or "Unknown device",
                        "untrusted_content": True})
        if len(devices) >= limit:
            break
    return devices


def bluetooth_list():
    try:
        proc = _run(["bluetoothctl", "devices"], timeout=5.0)
    except RuntimeError as exc:
        return _receipt("error", False, {"untrusted_content": True}, error=str(exc))
    if proc.returncode != 0:
        return _receipt("error", False, {"untrusted_content": True},
                        error=_command_error("bluetoothctl", proc))
    devices = parse_bluetooth_devices(proc.stdout)
    data = {"devices": devices, "count": len(devices), "backend": "bluetoothctl",
            "untrusted_content": True}
    return _receipt("completed", True, data,
                    message=f"Found {len(devices)} Bluetooth device(s).",
                    untrusted_content=True)


async def _bleak_scan(timeout):
    import bleak  # optional dependency, never required
    found = await bleak.BleakScanner.discover(timeout=timeout)
    devices = []
    for item in found:
        name = _sanitize(getattr(item, "name", "") or "Unknown device", 80)
        address = str(getattr(item, "address", ""))
        if not _MAC.match(address):
            continue
        devices.append({"address": address.upper(), "name": name,
                        "rssi": getattr(item, "rssi", None),
                        "untrusted_content": True})
    return devices


def bluetooth_scan(timeout=5, *, seconds=None):
    if seconds is not None:
        timeout = seconds
    if isinstance(timeout, bool):
        timeout = 5
    try:
        duration = max(1, min(int(timeout), 15))
    except (TypeError, ValueError):
        duration = 5
    if importlib.util.find_spec("bleak") is not None:
        try:
            import asyncio
            devices = asyncio.run(asyncio.wait_for(_bleak_scan(duration), timeout=duration + 2))
            data = {"devices": devices, "count": len(devices), "backend": "bleak",
                    "untrusted_content": True}
            return _receipt("completed", True, data,
                            message=f"Found {len(devices)} Bluetooth device(s).",
                            untrusted_content=True)
        except Exception:
            pass  # fall through to bounded bluetoothctl scan
    try:
        proc = _run(["bluetoothctl", "--timeout", str(duration), "scan", "on"],
                    timeout=duration + 3)
        if proc.returncode != 0:
            return _receipt("error", False, {"untrusted_content": True},
                            error=_command_error("bluetoothctl", proc))
    except RuntimeError as exc:
        return _receipt("error", False, {"untrusted_content": True}, error=str(exc))
    listed = bluetooth_list()
    if listed.get("status") != "completed":
        return listed
    data = {**listed["data"], "backend": "bluetoothctl", "untrusted_content": True}
    return _receipt("completed", True, data,
                    message=f"Found {data['count']} Bluetooth device(s).",
                    untrusted_content=True)


# ── local notifications (sending / reading) ─────────────────────
def notifications_list(limit=5, app_filter=None):
    from . import notifications
    try:
        limit_i = max(1, min(int(limit), 10))
    except (TypeError, ValueError):
        limit_i = 5
    items = notifications.get_latest_notifications(limit=limit_i, app_filter=app_filter)
    data = {"notifications": items, "count": len(items), "untrusted_content": True}
    return _receipt("completed", True, data,
                    message=f"Read {len(items)} desktop notification(s).",
                    untrusted_content=True)


def send_notification(text, title="Starlight"):
    body = _sanitize(text, 400)
    title_s = _sanitize(title or "Starlight", 80) or "Starlight"
    if not body:
        return _receipt("error", False, {}, error="Notification text is required.")
    try:
        proc = _run(["notify-send", "--app-name", "Starlight", title_s, body], timeout=4.0)
    except RuntimeError as exc:
        return _receipt("error", False, {}, error=str(exc))
    if proc.returncode != 0:
        return _receipt("error", False, {}, error=_command_error("notify-send", proc))
    return _receipt("completed", True, {"title": title_s, "body": body},
                    message="Desktop notification sent.")


# ── status + dispatch ───────────────────────────────────────────
def status():
    volume = get_volume()
    brightness = get_brightness()
    backend = wallpaper_backend()
    data = {
        "volume": volume.get("data", {}),
        "volume_ok": volume.get("status") == "completed",
        "brightness": brightness.get("data", {}),
        "brightness_ok": brightness.get("status") == "completed",
        "wallpaper_backend": backend,
    }
    verified = bool(data["volume_ok"] or data["brightness_ok"])
    status_value = "completed" if verified else "error"
    error = None if verified else (volume.get("error") or brightness.get("error")
                                   or "No desktop audio or brightness backend was readable.")
    return _receipt(status_value, verified, data,
                    message="Desktop status read." if verified else None, error=error)


def _dispatch_wifi(args):
    value = args.get("value")
    lowered = value.strip().lower() if isinstance(value, str) else ""
    if "monitor" in lowered or args.get("action") == "wifi_monitor":
        return _wifi_refuse_monitor()
    if args.get("action") == "wifi_status" or lowered in ("status", "state"):
        return wifi_status(enrich=bool(args.get("enrich")))
    if args.get("action") == "wifi_disconnect" or lowered in ("off", "disconnect"):
        return wifi_disconnect()
    if args.get("action") == "wifi_connect":
        return wifi_connect(value, args.get("password"))
    if args.get("action") == "wifi_list" or not value:
        return wifi_list(enrich=bool(args.get("enrich")))
    if lowered.startswith("connect "):
        return wifi_connect(value.split(" ", 1)[1].strip(), args.get("password"))
    return wifi_list(enrich=bool(args.get("enrich")))


def dispatch(args):
    """Execute one validated os_control action and return a truthful receipt."""
    from control_state import locked_on_disk
    if locked_on_disk():
        return _receipt("skipped", False, {}, message="Assistant locked.")
    if not isinstance(args, dict):
        return _receipt("error", False, {}, error="os_control expects an argument object.")
    action = args.get("action")
    value = args.get("value")
    try:
        if action == "status":
            return status()
        if action == "volume":
            if "percent" in args:
                return set_volume(args["percent"])
            if isinstance(value, str) and value.strip().lower() in ("up", "down"):
                return adjust_volume(5 if value.strip().lower() == "up" else -5)
            return get_volume()
        if action == "mute":
            return set_mute(args.get("muted", True))
        if action == "unmute":
            return set_mute(False)
        if action == "brightness":
            if "percent" in args:
                return set_brightness(args["percent"])
            return get_brightness()
        if action == "wallpaper":
            if isinstance(value, str) and value.strip():
                return set_wallpaper(value)
            return get_wallpaper()
        if action in ("wifi", "wifi_list", "wifi_status", "wifi_connect", "wifi_disconnect"):
            return _dispatch_wifi(args)
        if action in ("wifi_monitor", "wifi_monitor_mode"):
            return _wifi_refuse_monitor()
        if action in ("bluetooth", "bluetooth_list"):
            if isinstance(value, str) and value.strip().lower() == "scan":
                return bluetooth_scan(args.get("seconds", 5))
            if isinstance(value, str) and "monitor" in value.strip().lower():
                return _wifi_refuse_monitor()
            return bluetooth_list()
        if action in ("bluetooth_scan", "scan_bluetooth"):
            return bluetooth_scan(args.get("seconds", 5))
        if action in ("notifications", "notification_list"):
            return notifications_list(args.get("limit", 5), args.get("app_filter"))
        if action in ("notify", "send_notification"):
            return send_notification(value or args.get("text") or "",
                                     args.get("title") or "Starlight")
        if action in ("sound", "play_sound", "cue"):
            return play_sound(value or "chime", wait=args.get("wait") is True)
        if action == "stop_sound":
            return stop_sounds()
        return _receipt("error", False, {"action": _sanitize(action, 40)},
                        error="Unsupported os_control action.")
    except Exception as exc:  # never leak a traceback or claim success
        return _receipt("error", False, {"action": _sanitize(action, 40)},
                        error=f"{type(exc).__name__}: {exc}")
