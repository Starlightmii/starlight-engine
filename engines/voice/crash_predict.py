"""Crash prediction — predict failures before they happen (GOAL.md Workstream L).

"no crash, prevent any crash, predict it and tell or take auto action."

Goes beyond threshold alerts: tracks trends over time and extrapolates to
predict WHEN a resource will be exhausted, then takes auto-action.

Signals:
  - Disk fill rate  -> predict days until full; auto-clean temp files
  - VRAM trend      -> detect leak (monotonic rise); warn
  - RAM/swap trend  -> detect pressure building
  - Service restart count -> detect crash loops
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import time
from collections import deque
from dataclasses import dataclass

logger = logging.getLogger("crash_predict")

CHURN_WINDOW_S = 600.0   # restarts inside 10 min = a crash loop
STATE_PATH = os.path.expanduser("~/.hermes/moonlight-voice/crash_predict_state.json")
MAX_SAMPLES = 288  # ~96 minutes at the monitor's 20-second interval
DISK_SAMPLE_FORMAT = "user_available_percent_v1"


def _run(cmd: str, timeout: float = 5.0) -> str:
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True,
                              timeout=timeout).stdout.strip()
    except Exception:
        return ""


def read_disk_pct(path: str = "/home") -> float:
    """Keep precise user-accessible utilization; rounded df steps invent trends."""
    try:
        usage = shutil.disk_usage(path)
        return 100.0 * usage.used / (usage.used + usage.free)
    except (OSError, ZeroDivisionError):
        return -1.0


def read_vram_used_mib() -> int:
    out = _run("nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>/dev/null")
    try:
        return int(out.splitlines()[0].strip())
    except Exception:
        return -1


def read_ram_pct() -> float:
    out = _run("free | awk '/Mem:/{printf \"%.1f\", $3/$2*100}'")
    try:
        return float(out)
    except Exception:
        return -1.0


def read_swap_pct() -> float:
    out = _run("free | awk '/Swap:/{if($2>0) printf \"%.1f\", $3/$2*100; else print 0}'")
    try:
        return float(out)
    except Exception:
        return -1.0


def service_restart_count(name: str) -> int:
    """NRestarts from systemd (crash-loop detection)."""
    out = _run(f"systemctl --user show {name} -p NRestarts --value 2>/dev/null")
    try:
        return int(out.strip())
    except Exception:
        return 0


@dataclass
class Prediction:
    resource: str
    current: float
    rate_per_hour: float      # units/hour (positive = worsening)
    hours_to_limit: float     # -1 if not trending toward limit
    action_taken: str = ""
    trend_ready: bool = True

    @property
    def risk(self) -> str:
        if self.hours_to_limit == 0:
            return "critical"
        if not self.trend_ready:
            return "unknown"
        if self.hours_to_limit < 0:
            return "stable"
        if self.hours_to_limit < 1:
            return "critical"
        if self.hours_to_limit < 6:
            return "high"
        if self.hours_to_limit < 24:
            return "elevated"
        return "low"


class CrashPredictor:
    """Tracks resource trends and predicts exhaustion."""

    def __init__(self):
        self.samples: dict[str, deque] = {
            "disk": deque(maxlen=MAX_SAMPLES),
            "vram": deque(maxlen=MAX_SAMPLES),
            "ram": deque(maxlen=MAX_SAMPLES),
            "swap": deque(maxlen=MAX_SAMPLES),
        }
        self.restart_baseline: dict[str, int] = {}
        # last observed NRestarts + when it last MOVED (see
        # check_crash_loops): lifetime counts are not churn.
        self.restart_seen: dict[str, dict] = {}
        self._load()

    # ---- persistence ----
    def _load(self):
        try:
            with open(STATE_PATH) as f:
                d = json.load(f)
            for k in self.samples:
                # Legacy disk history was rounded to whole percentages.
                # Keep other history, but start this corrected series afresh.
                if k == "disk" and d.get("disk_sample_format") != DISK_SAMPLE_FORMAT:
                    continue
                for ts, v in d.get(k, []):
                    self.samples[k].append((ts, v))
            self.restart_baseline = d.get("restart_baseline", {})
            self.restart_seen = d.get("restart_seen", {})
        except Exception:
            pass

    def _save(self):
        try:
            os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
            d: dict = {k: list(v) for k, v in self.samples.items()}
            d["disk_sample_format"] = DISK_SAMPLE_FORMAT
            d["restart_baseline"] = self.restart_baseline
            d["restart_seen"] = self.restart_seen
            with open(STATE_PATH, "w") as f:
                json.dump(d, f)
        except Exception as e:
            logger.warning("crash_predict save failed: %s", e)

    # ---- sampling ----
    def sample(self):
        now = time.time()
        self.samples["disk"].append((now, read_disk_pct()))
        self.samples["vram"].append((now, read_vram_used_mib()))
        self.samples["ram"].append((now, read_ram_pct()))
        self.samples["swap"].append((now, read_swap_pct()))
        self._save()

    # ---- trend math ----
    @staticmethod
    def _trend(series: deque) -> tuple[float, float]:
        """Least-squares slope (units/hour) + current value.

        Requires >= 6 samples spanning >= 10 minutes, else slope is treated
        as 0 (too little data -> noisy slope would cause false critical alerts).
        """
        pts = [(ts, v) for ts, v in series if v >= 0]
        if len(pts) < 6:
            return 0.0, (pts[-1][1] if pts else -1.0)
        span_h = (pts[-1][0] - pts[0][0]) / 3600.0
        if span_h < (10 / 60.0):  # need >= 10 min of history
            return 0.0, pts[-1][1]
        t0 = pts[0][0]
        xs = [(t - t0) / 3600.0 for t, _ in pts]
        ys = [v for _, v in pts]
        n = len(xs)
        mx, my = sum(xs) / n, sum(ys) / n
        num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        den = sum((x - mx) ** 2 for x in xs)
        slope = num / den if den else 0.0
        return slope, ys[-1]

    def predict(self) -> list[Prediction]:
        out: list[Prediction] = []
        limits = {"disk": 100.0, "vram": 6144.0, "ram": 100.0, "swap": 100.0}
        for res, limit in limits.items():
            slope, cur = self._trend(self.samples[res])
            if cur < 0:
                continue
            points = [(ts, value) for ts, value in self.samples[res] if value >= 0]
            ready = len(points) >= 6 and points[-1][0] - points[0][0] >= 600.0
            if cur >= limit:
                hrs = 0.0
            elif ready and slope > 0:
                hrs = (limit - cur) / slope
            else:
                hrs = -1.0
            out.append(Prediction(res, cur, slope, hrs, trend_ready=ready))
        return out

    # ---- auto-actions ----
    def auto_clean_disk(self) -> str:
        """Free space when disk is trending full."""
        freed = []
        # journal vacuum
        r = _run("journalctl --user --vacuum-size=50M 2>&1 | tail -1", timeout=20)
        if r:
            freed.append("journal vacuumed")
        # temp files older than 2 days
        r = _run("find /tmp -user starlight -type f -mtime +2 -delete 2>/dev/null; echo ok")
        freed.append("old /tmp cleaned")
        return "; ".join(freed) if freed else "nothing to clean"

    def check_crash_loops(self, services: list[str]) -> list[str]:
        """Detect services restarting excessively (crash loops).

        A REAL crash loop is recent churn: NRestarts climbing inside a few
        minutes. The old rule compared against a baseline latched on the
        very first observation and never moved it — so a unit that had
        already restarted 226 times (before the detector ever ran) warned
        "restarted 229x since baseline" FOREVER, and it even spoke the
        warning through TTS. NRestarts is lifetime-cumulative and only
        resets when systemd forgets the unit, so lifetime-vs-baseline is
        not a crash-loop signal at all.

        Now: remember when the count last CHANGED. Churn inside
        CHURN_WINDOW_S is a crash loop; a unit that has been quiet for
        longer than that has proven stable, and its baseline ratchets up so
        the alert clears itself.
        """
        alerts = []
        now = time.time()
        for svc in services:
            n = service_restart_count(svc)
            seen = self.restart_seen.get(svc) or {}
            last_n, last_change = seen.get("n"), seen.get("changed", 0.0)
            if last_n is None or n != last_n:
                last_change = now          # the count moved → churn window opens
            self.restart_seen[svc] = {"n": n, "changed": last_change}
            if svc not in self.restart_baseline:
                # first sight: whatever it is already at becomes the
                # reference — a unit that churned before the detector ran
                # is not, retroactively, a crash loop
                self.restart_baseline[svc] = n
            churn = n - self.restart_baseline[svc]
            if churn >= 3 and (now - last_change) <= CHURN_WINDOW_S:
                age = max(0, int(now - last_change))
                alerts.append(
                    f"{svc} restarted {churn}x in the last "
                    f"{age}s (crash loop)")
            elif (now - last_change) > CHURN_WINDOW_S:
                # stable long enough → that count is the new normal
                self.restart_baseline[svc] = n
        self._save()
        return alerts

    # ---- report ----
    def report(self) -> str:
        preds = self.predict()
        if not preds:
            return "Not enough trend data yet — still learning."
        lines = []
        for p in preds:
            unit = "%" if p.resource in ("disk", "ram", "swap") else " MiB"
            if p.hours_to_limit == 0:
                lines.append(f"{p.resource}: {p.current:.0f}{unit}, already at the monitored limit (critical)")
            elif p.risk == "unknown":
                lines.append(f"{p.resource}: {p.current:.0f}{unit}, collecting trend data")
            elif p.risk == "stable":
                lines.append(f"{p.resource}: {p.current:.0f}{unit}, stable")
            else:
                lines.append(
                    f"{p.resource}: {p.current:.0f}{unit}, rising "
                    f"{p.rate_per_hour:.1f}{unit}/h — full in ~{p.hours_to_limit:.0f}h ({p.risk})")
        return "Crash forecast: " + "; ".join(lines)


# ---- module-level singleton + CLI ----
_predictor: CrashPredictor | None = None


def get_predictor() -> CrashPredictor:
    global _predictor
    if _predictor is None:
        _predictor = CrashPredictor()
    return _predictor


def crash_report() -> str:
    p = get_predictor()
    p.sample()
    return p.report()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    p = get_predictor()
    p.sample()
    print(p.report())
    print("crash loops:", p.check_crash_loops(
        ["starlight-voice-loop", "parakeet-asr", "moonlight-tts", "starlight-engine"]))
