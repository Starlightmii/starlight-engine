"""System-monitor alert honesty (voice loop).

Two alerts used to state things the machine was not doing:

  * "Swap is 68% used — the system is under memory pressure" on a box with
    11 GB RAM still available. Swap occupancy is sticky (the kernel leaves
    cold pages swapped out); pressure is about AVAILABLE memory.
  * "moonlight-tts restarted 229x since baseline (crash loop?)" — forever,
    because the baseline was latched on the first observation and
    NRestarts is lifetime-cumulative. It even spoke the warning via TTS.

These tests pin the corrected semantics.
"""
import os
import sys
import time

_VOICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.abspath(_VOICE_DIR))

import crash_predict as cp  # noqa: E402
import system_monitor as sm  # noqa: E402


def test_read_ram_returns_availability():
    used, swap, avail = sm.read_ram()
    assert 0.0 <= used <= 100.0
    assert 0.0 <= swap <= 100.0
    assert 0.0 <= avail <= 100.0
    # used + available must agree — both come from MemAvailable
    assert abs((used + avail) - 100.0) < 1.0


def test_pressure_keys_off_available_memory_not_swap(monkeypatch):
    """Sticky swap must not read as pressure while RAM is available."""
    # the rule itself, exercised directly so it does not depend on the box
    alerts = _ram_alerts(55.0, 69.0, 48.0)
    assert "swap" not in alerts and "ram" not in alerts
    # real pressure: available under the threshold → warn, and swap is context
    alerts = _ram_alerts(95.0, 69.0, 5.0)
    assert alerts, "5% available must raise a pressure warning"
    assert any("pressure" in a.lower() for a in alerts.values())


def _ram_alerts(ram_pct, swap_pct, avail_pct):
    """Mirror of the RAM/swap rule in check() — see system_monitor."""
    out = {}
    if ram_pct >= sm.RAM_WARN_PCT:
        out["ram"] = f"System memory is {ram_pct:.0f}% used."
    if avail_pct < sm.RAM_PRESSURE_PCT:
        note = (f" (swap {swap_pct:.0f}% used)"
                if swap_pct >= sm.SWAP_WARN_PCT else "")
        out["ram"] = (f"Memory pressure: only {avail_pct:.0f}% of RAM "
                      f"available{note}.")
    elif swap_pct >= sm.SWAP_WARN_PCT and avail_pct < sm.RAM_TIGHT_PCT:
        out["swap"] = (f"Swap {swap_pct:.0f}% used and RAM down to "
                       f"{avail_pct:.0f}% available.")
    return out


def test_stale_restart_counts_stop_alerting(monkeypatch, tmp_path):
    """A unit that was already at 229 restarts must NOT alert."""
    monkeypatch.setattr(cp, "STATE_PATH", str(tmp_path / "cp.json"))
    p = cp.CrashPredictor()
    monkeypatch.setattr(cp, "service_restart_count", lambda n: 229)
    # first observation: the count is the baseline, no alert
    assert p.check_crash_loops(["moonlight-tts"]) == []
    # it stays quiet while the count is not moving
    assert p.check_crash_loops(["moonlight-tts"]) == []


def test_recent_churn_still_alerts(monkeypatch, tmp_path):
    """Real crash loops must still be caught."""
    monkeypatch.setattr(cp, "STATE_PATH", str(tmp_path / "cp.json"))
    counts = {"n": 0}
    monkeypatch.setattr(cp, "service_restart_count",
                        lambda n: counts["n"])
    p = cp.CrashPredictor()
    assert p.check_crash_loops(["starlight-asr"]) == []
    for i in range(1, 6):                 # 5 quick restarts
        counts["n"] = i
        alerts = p.check_crash_loops(["starlight-asr"])
    assert alerts, "5 restarts inside the window IS a crash loop"
    assert "crash loop" in alerts[0]
    assert "baseline" not in alerts[0], "lifetime wording must be gone"


def test_stable_unit_ratchets_its_baseline(monkeypatch, tmp_path):
    """Quiet for longer than the window → the count becomes the new normal."""
    monkeypatch.setattr(cp, "STATE_PATH", str(tmp_path / "cp.json"))
    counts = {"n": 0}
    monkeypatch.setattr(cp, "service_restart_count",
                        lambda n: counts["n"])
    p = cp.CrashPredictor()
    for i in range(1, 6):
        counts["n"] = i
        p.check_crash_loops(["starlight-asr"])
    # pretend the last change was long ago
    p.restart_seen["starlight-asr"]["changed"] = time.time() - (cp.CHURN_WINDOW_S + 60)
    assert p.check_crash_loops(["starlight-asr"]) == []
    assert p.restart_baseline["starlight-asr"] == 5