"""Historical F1 GPU fallback. Current aggregate and split come from /stats.
Only the polling worker reads this bounded, timestamped CSV tail.
"""
from __future__ import annotations

import csv
import io
import os
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CSV_PATH = REPO / "logs" / "vram.csv"

# kit palette keys per process kind (the demo splits llm/asr/tts)
KIND_KEY = {"llm": "lav", "asr": "cyan", "tts": "pink", "other": "faint"}
KIND_ORDER = ("llm", "asr", "tts", "other")

# the log is written every 30 s — anything older is history, not state
STALE_S = 45


def _tail(path: Path, nbytes: int = 32768) -> list[dict]:
    """The last rows of the CSV (the header is read separately)."""
    try:
        with open(path, "rb") as fh:
            head = fh.readline(4096).decode("utf-8", "replace").strip()
            try:
                fh.seek(-nbytes, os.SEEK_END)
            except OSError:
                fh.seek(0)
            text = fh.read(nbytes).decode("utf-8", "replace")
    except OSError:
        return []
    if "\n" in text:
        text = text.split("\n", 1)[1]
    try:
        return list(csv.DictReader(io.StringIO(text),
                                   fieldnames=head.split(",")))
    except Exception:
        return []


def read_tick(now: float | None = None) -> dict | None:
    """The newest tick of logs/vram.csv.

    Returns {"parts": [(kind, mib), ...], "used_mib", "total_mib",
    "free_mib", "ts", "history": [used_frac, ...]} or None when the log
    is missing, empty or stale.
    """
    rows = [r for r in _tail(CSV_PATH) if r.get("ts")]
    if not rows:
        return None
    newest = rows[-1]["ts"]
    group = [r for r in rows if r["ts"] == newest]
    if not group:
        return None
    try:                                    # the log stamps local time
        import datetime as _dt
        stamped = _dt.datetime.fromisoformat(newest).timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    ref = now if now is not None else time.time()
    if not stamped or ref - stamped > STALE_S or stamped - ref > 5:
        return None
    parts: dict[str, int] = {}
    used = total = free = 0
    for r in group:
        kind = (r.get("kind") or "other").strip().lower()
        try:
            mib = int(float(r.get("used_mib") or 0))
        except (TypeError, ValueError):
            mib = 0
        if kind == "total":
            try:
                used = int(float(r.get("used_mib") or 0))
                total = int(float(r.get("gpu_total_mib") or 0))
                free = int(float(r.get("gpu_free_mib") or 0))
            except (TypeError, ValueError):
                pass
            continue
        parts[kind] = parts.get(kind, 0) + mib
    if not total:
        try:
            total = int(float(group[-1].get("gpu_total_mib") or 0))
            used = int(float(group[-1].get("gpu_used_mib") or 0))
            free = int(float(group[-1].get("gpu_free_mib") or 0))
        except (TypeError, ValueError):
            return None
    if not total or not parts:
        return None
    ordered = [(k, parts[k]) for k in KIND_ORDER if parts.get(k)]
    ordered += [(k, v) for k, v in sorted(parts.items())
                if k not in KIND_ORDER and v]
    # history: the used column per tick, oldest → newest
    by_ts: dict[str, int] = {}
    for r in rows:
        try:
            by_ts[r["ts"]] = int(float(r.get("gpu_used_mib") or 0))
        except (TypeError, ValueError):
            continue
    hist = [by_ts[ts] / total for ts in sorted(by_ts)[-30:]] if total else []
    return {"parts": ordered, "used_mib": used, "total_mib": total,
            "free_mib": free, "ts": newest, "sampled_at": stamped, "age_s": max(0, ref - stamped), "history": hist}


def split(now: float | None = None) -> dict | None:
    """The historical per-process VRAM split (see read_tick)."""
    return read_tick(now)
