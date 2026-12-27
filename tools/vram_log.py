#!/usr/bin/env python3
"""Step 3(c): sample per-process VRAM to logs/vram.csv every invocation.

Designed to be driven by a systemd user timer (default 30 s). One row per
process per tick, plus a summary row. Never raises: logging must not be
able to break the assistant.

    python3 tools/vram_log.py            # append one tick
    python3 tools/vram_log.py --print    # also dump to stdout
"""
import argparse
import csv
import datetime
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CSV_PATH = os.path.join(REPO, "logs", "vram.csv")
HEADER = ["ts", "kind", "pid", "process", "used_mib", "gpu_used_mib",
          "gpu_total_mib", "gpu_free_mib"]

# Friendly names for the processes we care about, so the CSV is readable
# months later without cross-referencing pids.
LABELS = (
    ("llama-server", "llm"),
    ("starlight_tts_ggml", "tts"),
    ("engines/tts/lite_server.py", "tts"),
    ("asr_service.run", "asr"),
    ("parakeet", "asr"),
)


def _sh(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True,
                              timeout=15).stdout.strip()
    except Exception:
        return ""


def gpu_totals():
    out = _sh(["nvidia-smi", "--query-gpu=memory.used,memory.total,memory.free",
               "--format=csv,noheader,nounits"])
    if not out:
        return None, None, None
    parts = [p.strip() for p in out.splitlines()[0].split(",")]
    try:
        return int(parts[0]), int(parts[1]), int(parts[2])
    except Exception:
        return None, None, None


def gpu_processes():
    """[(pid, name, used_mib)] straight from nvidia-smi."""
    out = _sh(["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory",
               "--format=csv,noheader,nounits"])
    rows = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        try:
            rows.append((int(parts[0]), parts[1], int(parts[2])))
        except Exception:
            continue
    return rows


def _cmdline(pid):
    """Full argv for a pid; nvidia-smi usually reports only "python"."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            return fh.read().replace(b"\x00", b" ").decode("utf-8", "replace").strip()
    except Exception:
        return ""


def label_for(name, pid=None):
    """nvidia-smi's process_name is often bare 'python', so disambiguate via
    /proc cmdline - otherwise the TTS logs as 'other' forever."""
    hay = f"{name} {_cmdline(pid)}" if pid else name
    for needle, lab in LABELS:
        if needle in hay:
            return lab
    return "other"


def tick():
    ts = datetime.datetime.now().isoformat(timespec="seconds")
    used, total, free = gpu_totals()
    rows = []
    procs = gpu_processes()
    for pid, name, mib in procs:
        full = _cmdline(pid) or name
        rows.append([ts, label_for(name, pid), pid, full[:60], mib,
                     used, total, free])
    rows.append([ts, "TOTAL", "", f"{len(procs)} procs",
                 sum(r[4] for r in rows), used, total, free])
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--print", dest="dump", action="store_true")
    args = ap.parse_args()
    try:
        rows = tick()
        if not rows:
            return 0
        os.makedirs(os.path.dirname(CSV_PATH), exist_ok=True)
        new = not os.path.exists(CSV_PATH) or os.path.getsize(CSV_PATH) == 0
        with open(CSV_PATH, "a", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(HEADER)
            w.writerows(rows)
        if args.dump:
            for r in rows:
                print(f"{r[0]}  {r[1]:6} {r[3][:34]:34} {r[4]:>6} MiB")
        return 0
    except Exception as e:      # logging must never break the assistant
        print(f"vram_log: {e}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())