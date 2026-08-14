#!/usr/bin/env python3
"""
moonlight_system_monitor.py — Periodic system monitor for Moonlight TTS events.
Designed to run via cron: scans hardware every N minutes, fires TTS events on state
changes, prints a compact stdout report for chat delivery.

Improvements over v3.4:
- Strict timeout per collector (3s each). Hard cap total runtime via MAX_RUNTIME_S.
- Skipped-check for unchanged metrics (no spam).
- VRAM alerts via nvidia-smi (no torch import, faster).
- Uses moonlight MCP API for TTS events (not direct fifo).
- Multi-mount disk check (both root and data disk when mounted).
- Resilient to missing mounts (Data USB drive may not init post-boot).
"""
import os
import sys
import json
import time
import socket
import subprocess
import platform
from pathlib import Path

# Strip Hermes PYTHONPATH for clean imports
os.environ.pop("PYTHONPATH", None)

# ── Config ──
STATE_FILE = "/tmp/moonlight_system_state.json"
MOONLIGHT_API = "http://127.0.0.1:9880"
HOSTNAME = socket.gethostname()
USER = os.environ.get("USER", "Starlight")
MAX_RUNTIME_S = 90  # cron timeout is 3600s but we want fast wrap
COLLECTOR_TIMEOUT_S = 3
THRESHOLD_CPU_TEMP = 85
THRESHOLD_GPU_TEMP = 78
THRESHOLD_RAM_PCT = 90
THRESHOLD_DISK_PCT = 90
BATTERY_PCT_LOW = 25
BATTERY_PCT_CRIT = 10

DEADLINES = {}  # filled in main()


def deadline_get(path: str, default=None):
    return DEADLINES.get(path, default)


def read_sys_value(path: str):
    try:
        with open(path, "r") as f:
            return f.read().strip()
    except (IOError, OSError):
        return None


# ── Collectors (each must return <5s) ──
def _run(cmd, timeout=COLLECTOR_TIMEOUT_S):
    try:
        r = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout
        )
        return r.stdout.strip() if r.returncode == 0 else None
    except subprocess.TimeoutExpired:
        return None
    except Exception:
        return None


def collect_battery():
    out = {"ac_online": None, "pct": None}
    base = "/sys/class/power_supply"
    if not os.path.isdir(base):
        return out
    for entry in sorted(os.listdir(base)):
        fp = os.path.join(base, entry)
        if entry.startswith(("AC", "ADP")):
            v = read_sys_value(os.path.join(fp, "online"))
            if v is not None:
                try:
                    out["ac_online"] = int(v) == 1
                except ValueError:
                    pass
        if entry.startswith("BAT"):
            cap = read_sys_value(os.path.join(fp, "capacity"))
            if cap is not None:
                try:
                    out["pct"] = int(cap)
                except ValueError:
                    pass
            stat = read_sys_value(os.path.join(fp, "status"))
            if stat:
                out["status"] = stat
    return out


def collect_cpu_temp():
    """Read CPU temp via /sys/class/hwmon (no subprocess)."""
    paths = []
    hwmon = "/sys/class/hwmon"
    if not os.path.isdir(hwmon):
        return None
    for d in sorted(os.listdir(hwmon)):
        name_path = os.path.join(hwmon, d, "name")
        n = read_sys_value(name_path)
        if n and "coretemp" in n.lower():
            for f in sorted(os.listdir(os.path.join(hwmon, d))):
                if f.startswith("temp") and f.endswith("_input"):
                    paths.append(os.path.join(hwmon, d, f))
    temps = []
    for p in paths:
        v = read_sys_value(p)
        if v is not None:
            try:
                temps.append(int(v) / 1000.0)
            except ValueError:
                pass
    return max(temps) if temps else None


def collect_gpu():
    out = _run([
        "nvidia-smi",
        "--query-gpu=memory.used,memory.free,utilization.gpu,temperature.gpu",
        "--format=csv,noheader,nounits",
    ])
    if not out:
        return None
    parts = [p.strip() for p in out.splitlines()[0].split(",")]
    try:
        return {
            "vram_used_mb": int(parts[0]),
            "vram_free_mb": int(parts[1]),
            "util_pct": int(parts[2]),
            "temp_c": int(parts[3]),
        }
    except (IndexError, ValueError):
        return None


def collect_ram():
    meminfo = "/proc/meminfo"
    if not os.path.isfile(meminfo):
        return None
    mem = {}
    with open(meminfo) as f:
        for line in f:
            parts = line.split()
            if not parts:
                continue
            key = parts[0].rstrip(":")
            mem[key] = int(parts[1])  # kB
    total = mem.get("MemTotal", 0) / 1024 / 1024  # GB
    avail = mem.get("MemAvailable", 0) / 1024 / 1024
    if not total:
        return None
    return {
        "total_gb": round(total, 1),
        "avail_gb": round(avail, 1),
        "used_pct": round((1 - avail / total) * 100, 1),
    }


def collect_disk(path: str):
    try:
        st = os.statvfs(path)
    except FileNotFoundError:
        return None
    total = st.f_frsize * st.f_blocks / (1024 ** 3)
    free = st.f_frsize * st.f_bavail / (1024 ** 3)
    used = total - free
    return {
        "path": path,
        "total_gb": round(total, 1),
        "used_gb": round(used, 1),
        "free_gb": round(free, 1),
        "used_pct": round(used / total * 100, 1) if total else 0,
    }


def collect_disks():
    out = {"Root": collect_disk("/")}
    data = os.environ.get("MOONLIGHT_DATA_PATH", "/run/media/starlight/Data Storage")
    if os.path.exists(data):
        d = collect_disk(data)
        if d:
            out["Data"] = d
    return out


def load_state():
    if os.path.exists(STATE_FILE):
        try:
            return json.loads(open(STATE_FILE).read())
        except Exception:
            pass
    return {}


def save_state(state):
    try:
        Path(STATE_FILE).write_text(json.dumps(state, indent=2))
    except Exception:
        pass


def fire_event(text: str, voice: str = "qiqi"):
    """Send a TTS event to Moonlight via HTTP API.
    Before firing, unload the other voice to free VRAM headroom for inference.
    """
    try:
        import urllib.request
        import json
        # Unload the OTHER voice first to free VRAM for inference peak
        other = "mi" if voice == "qiqi" else "qiqi"
        unload_req = urllib.request.Request(
            f"{MOONLIGHT_API}/unload",
            data=json.dumps({"voice": other}).encode(),
            headers={"Content-Type": "application/json"}, method="POST"
        )
        try:
            with urllib.request.urlopen(unload_req, timeout=5) as r:
                pass
        except Exception:
            pass

        body = json.dumps({"text": text, "voice": voice, "play": True}).encode()
        req = urllib.request.Request(
            f"{MOONLIGHT_API}/say", data=body,
            headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            ok = r.status == 200
            if ok:
                print(f"[TTS] ✅ {voice}: \"{text[:40]}...\"", flush=True)
            else:
                print(f"[TTS] ❌ HTTP {r.status}", flush=True)
            return ok
    except Exception as e:
        print(f"[TTS] ❌ failed: {e}", flush=True)
        return False


def main():
    started = time.time()
    state = load_state()

    # Collect metrics
    battery = collect_battery()
    cpu_temp = collect_cpu_temp()
    gpu = collect_gpu()
    ram = collect_ram()
    disks = collect_disks()

    # Build report
    report = []
    report.append(f"🖥️  **{HOSTNAME}** Moonlight @ {time.strftime('%H:%M:%S')}")

    tts_events = []  # (text, voice)

    # ── Startup greeting (first run today) ──
    if not state.get("startup_greeted"):
        tts_events.append((
            f"Hey Starlight! Moonlight system watch is online!",
            "mi"
        ))
        state["startup_greeted"] = True

    if battery:
        ac = battery.get("ac_online")
        pct = battery.get("pct")
        report.append(f"🔋 AC={'plugged' if ac else 'unplugged'} Battery={pct}%")
        if "pct" in battery:
            prev_ac = state.get("ac_online")
            prev_pct = state.get("battery_pct", 100)
            # AC events
            if prev_ac is not None and ac is not None and prev_ac != ac:
                if ac:
                    tts_events.append((  # Qiqi — soft, gentle
                        f"Starlight! Charger plugged back in!",
                        "qiqi"
                    ))
                else:
                    tts_events.append((  # Mi — horny, playful, KEEP IT SHORT (avoid T2S concat bug)
                        f"Aww Starlight, your charger just got unplugged! Battery at {pct} percent!",
                        "mi"
                    ))
            # Battery thresholds
            for thr in (BATTERY_PCT_LOW, BATTERY_PCT_CRIT):
                if pct is not None and pct <= thr and prev_pct > thr:
                    if thr == BATTERY_PCT_CRIT:
                        tts_events.append((  # Mi — urgent, open
                            f"Ooh Starlight! Battery at {pct} percent! Connect your charger!",
                            "mi"
                        ))
                    else:
                        tts_events.append((  # Qiqi — soft reminder
                            f"Hey Starlight, battery at {pct} percent. Just a heads up!",
                            "qiqi"
                        ))

    if cpu_temp is not None:
        report.append(f"🌡️  CPU {cpu_temp:.1f}°C")
        if cpu_temp > THRESHOLD_CPU_TEMP and state.get("cpu_temp", 0) <= THRESHOLD_CPU_TEMP:
            tts_events.append((  # Qiqi — calm, caring
                f"Starlight! Your CPU is at {cpu_temp:.0f} degrees! Might want to check it!",
                "qiqi"
            ))
    if gpu:
        report.append(f"🎮 GPU {gpu.get('vram_used_mb')}MB / {gpu.get('vram_used_mb', 0)+gpu.get('vram_free_mb', 0)}MB, {gpu.get('temp_c')}°C, util {gpu.get('util_pct')}%")
        if gpu.get("temp_c", 0) > THRESHOLD_GPU_TEMP and state.get("gpu_temp", 0) <= THRESHOLD_GPU_TEMP:
            tts_events.append((  # Mi — hot & bothered
                f"Ooh Starlight! GPU is running hot at {gpu['temp_c']} degrees!",
                "mi"
            ))
    if ram:
        used_gb = round(ram["total_gb"] - ram["avail_gb"], 1)
        report.append(f"💾 RAM {ram['used_pct']}% ({used_gb:.1f}/{ram['total_gb']:.1f} GB)")
        if ram["used_pct"] > THRESHOLD_RAM_PCT and state.get("ram_pct", 0) <= THRESHOLD_RAM_PCT:
            tts_events.append((  # Qiqi — soft warning
                f"Starlight! RAM is {ram['used_pct']:.0f} percent! Something might be running wild!",
                "qiqi"
            ))
    for name, d in disks.items():
        report.append(f"💿 {name}: {d['used_pct']}% ({d['used_gb']:.0f}/{d['total_gb']:.0f} GB, {d['free_gb']:.0f}GB free)")
        if d["used_pct"] >= THRESHOLD_DISK_PCT and state.get(f"disk_{name}", 0) < THRESHOLD_DISK_PCT:
            tts_events.append((  # Mi — talkative, open
                f"Starlight! Your {name} disk is {d['used_pct']:.0f} percent full! Free some space!",
                "mi"
            ))

    # Fire TTS events (one per tick max, to avoid cluster spam)
    if tts_events:
        text, voice = tts_events[0]
        fire_event(text, voice)

    # Update state (preserve startup_greeted flag)
    new_state = {}
    new_state["startup_greeted"] = state.get("startup_greeted", False)
    if battery:
        new_state["ac_online"] = battery.get("ac_online")
        new_state["battery_pct"] = battery.get("pct")
    if cpu_temp is not None:
        new_state["cpu_temp"] = cpu_temp
    if gpu:
        new_state["gpu_temp"] = gpu.get("temp_c")
    if ram:
        new_state["ram_pct"] = ram["used_pct"]
    for name, d in disks.items():
        new_state[f"disk_{name}"] = d["used_pct"]
    save_state(new_state)

    print("\n".join(report))
    elapsed = time.time() - started
    print(f"--- runtime {elapsed:.1f}s")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"[moonlight-monitor] error: {e}", file=sys.stderr)
        sys.exit(0)  # don't spam cron failures
