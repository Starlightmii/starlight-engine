"""F6 doctor invariants — pure logic, no live engine, no restarts.

These guard the single-source-of-truth rebuild: the flap/recovered
verdict, the log's stale-event filter, probe arity, and the restart
target table. Run: pytest engines/voice/tui4/doctor_f6_test.py -q
"""
# pyright: reportMissingImports=false
# repo-wide artifact: engines/ has no __init__.py, so root-absolute `engines.*`
# imports resolve at runtime (sys.path below) but not for the LSP. Shipped
# test_snapshots.py carries the identical 11 findings.
import os
import sys
import time

REPO_ROOT = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, REPO_ROOT)
os.environ.setdefault("TUI4_FROZEN", "1")  # never sweep the live engine

from engines.voice.tui4.pages import doctor as D  # noqa: E402  # pyright: ignore


def _row(unit="parakeet-asr", level="ok"):
    return {"name": unit, "level": level, "msg": "x", "src": "tcp",
            "detail": "d", "unit": unit, "flags": set(), "t": time.time()}


def test_fresh_down_event_on_up_probe_is_flap_not_green():
    """The headline bug: probe up + recent crit must read FLAP, never a
    silent green. This is the ASR-up-but-crit-down contradiction."""
    now = time.time()
    rows = [_row()]
    D.reconcile(rows, [{"key": "svc:parakeet-asr", "ts": now - 60}], now)
    assert "flap" in rows[0]["flags"]
    assert "recovered" not in rows[0]["flags"]


def test_stale_event_decays_to_recovered():
    """Past the re-alert cooldown the engine would have shouted again, so
    an old crit is history: recovered, not flap. (60-min-old ASR crit on a
    healthy probe = the real case from the F6 report.)"""
    now = time.time()
    rows = [_row()]
    D.reconcile(rows, [{"key": "svc:parakeet-asr", "ts": now - 3600}], now)
    assert "recovered" in rows[0]["flags"]
    assert "flap" not in rows[0]["flags"]


def test_down_probe_takes_no_event_flag():
    """Probe already says fail; an event adds nothing anyone can act on."""
    now = time.time()
    rows = [_row(level="fail")]
    D.reconcile(rows, [{"key": "svc:parakeet-asr", "ts": now - 10}], now)
    assert rows[0]["flags"] == set()


def test_reconcile_is_idempotent_across_paints():
    """_paint re-reconciles every frame; a flap must decay to recovered as
    it ages, and flags must never accumulate both states at once."""
    now = time.time()
    rows = [_row()]
    D.reconcile(rows, [{"key": "svc:parakeet-asr", "ts": now - 60}], now)
    assert rows[0]["flags"] == {"flap"}
    # same rows, later clock, older event -> decay, no stale flap
    D.reconcile(rows, [{"key": "svc:parakeet-asr", "ts": now - 60}],
                now + D.ALERT_COOLDOWN_S + 5)
    assert rows[0]["flags"] == {"recovered"}


def test_live_alerts_drops_stale_and_garbage():
    now = time.time()
    keep = [{"key": "k", "ts": now - 5}]
    stale = [{"key": "k", "ts": now - 99999}]
    bad = [{"key": "k", "ts": "nan"}, {"key": "no-ts"}, {"nokey": 1}]
    assert [a for _age, a in D.live_alerts(keep + stale + bad, now)] == keep


def test_flap_count_in_summary():
    now = time.time()
    rows = [_row(), _row("starlight-voice-loop", "ok")]
    D.reconcile(rows, [{"key": "svc:parakeet-asr", "ts": now - 30}], now)
    assert "1 flap" in D._summary(rows)


def test_every_probe_returns_the_declared_arity():
    """A probe that changes shape silently breaks the sweep's unpack."""
    for name, fn in D.CHECKS:
        out = fn()
        assert len(out) == 5, f"{name} -> {len(out)} values, expected 5"
        level, msg, src, detail, unit = out
        assert level in D.SEV, f"{name} level {level!r} not a known severity"
        assert all(isinstance(v, str) for v in (msg, src, detail, unit))


def test_restart_targets_are_real_units_or_blank():
    """'enter' runs systemctl --user restart <unit>. A wrong unit string is
    a shell to nothing; blank means 'no remediation', which the UI honours.

    The ASR row's unit is backend-dependent (P1): starlight-asr on the
    service backend, parakeet-asr on legacy — either is a real unit."""
    units = {fn()[4] for _n, fn in D.CHECKS if fn()[4]}
    assert "starlight-voice-loop" in units
    assert {"starlight-asr", "parakeet-asr"} & units, units
    assert "starlight-engine" in units  # orchestrator :8771


def test_probe_and_log_share_one_cooldown_constant():
    """The row (reconcile) and the log (telemetry/live_alerts) must agree,
    or the log contradicts the row — the exact class of bug being fixed.
    Both default to ALERT_COOLDOWN_S and neither hardcodes a different age."""
    import inspect
    src = inspect.getsource(D)
    assert src.count("ALERT_COOLDOWN_S") >= 4
    for lit in ("120", "600", "3600"):  # no rogue second cooldown
        assert f"cooldown: float = {lit}" not in src


def test_flap_row_renders_warn_not_green():
    """A flapping row must tint amber, and its markup must stay parseable
    (the F5 [*] crash class)."""
    now = time.time()
    r = _row()
    D.reconcile([r], [{"key": "svc:parakeet-asr", "ts": now - 30}], now)
    line = D._fmt_row(r, now)
    assert "flap" in line and "▲" in line
    assert "[*]" not in line                     # no invented style tag
    assert line.count("[/") <= line.count("[")   # balanced-ish markup
    assert "flap" in line.replace("[", "").replace("]", "")


def test_flap_renders_green_glyph_never_silent():
    """A flap must not print the ok glyph — that is the 'silent green'."""
    now = time.time()
    r = _row()
    D.reconcile([r], [{"key": "svc:parakeet-asr", "ts": now - 30}], now)
    assert D._fmt_row(r, now).lstrip().startswith(D.WARN)


def test_llm_probes_fault_only_the_mode_critical_leg(monkeypatch):
    """mode local → the :8081 leg down IS the fault; an idle cloud router
    is fine. (The row still shows the fresh probe, never hides it.)"""
    monkeypatch.setattr(D, "_llm_mode", lambda: "local")
    monkeypatch.setattr(D, "_port_open", lambda *a, **k: False)
    assert D._c_llm_local()[0] == "fail"
    assert D._c_llm_router()[0] == "ok"
    monkeypatch.setattr(D, "_port_open", lambda *a, **k: True)
    assert D._c_llm_local()[0] == "ok"
    assert D._c_llm_router()[0] == "ok"


def test_llm_probes_omni_idles_the_local_fallback(monkeypatch):
    """mode omni → :8081 down is NORMAL (loads on demand); the router is
    the needed leg. v1 voice_tui.make_pipeline_flow semantics."""
    monkeypatch.setattr(D, "_llm_mode", lambda: "omni")
    monkeypatch.setattr(D, "_port_open", lambda *a, **k: False)
    assert D._c_llm_local()[0] == "ok"
    assert D._c_llm_router()[0] == "fail"
