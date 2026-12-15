"""L0.3 + L0.4 unit tests — store truthfulness invariants.

L0.3: /perf turns must carry REAL epochs (joined from /timeline), never
      the phantom ts:0 the engine emits (TUI-ISSUES #17).
L0.4: the reconcile invariant — an unmeasured metric renders "n/a",
      NEVER 0 / dash / bare-ms. 0 is not a measurement.

Run:  python -m pytest engines/voice/tui4/test_store_l0.py -q
"""
from __future__ import annotations

import math
import os

# TUI4_FROZEN must be set BEFORE importing engines.voice.tui4:
# the package __init__ pulls in app -> every page, and
# pages/settings.py captures _FROZEN at import time. Imported
# after test_snapshots.py (which sets it) the goldens are
# deterministic; imported first without it, _vs() would hit
# the live :9880 and the settings golden would drift.
os.environ.setdefault("TUI4_FROZEN", "1")

from . import store as store_mod
from .store import STORE


def _mk() -> store_mod.Store:
    """Fresh store instance (the module singleton is process-wide)."""
    return store_mod.Store()


def _stub_perf(monkeypatch, payload: dict) -> None:
    """Make ENGINE.perf() return the fixture (the poller re-fetches)."""
    monkeypatch.setattr(store_mod.ENGINE, "perf", lambda: payload)


# ── L0.3: the ts-join (TUI-ISSUES #17) ─────────────────────────────
def test_turns_get_real_epochs_from_timeline(monkeypatch) -> None:
    """A /perf turn arrives ts:0; /timeline supplies the real epoch."""
    st = _mk()
    st._set("timeline", {"timeline": [
        {"event": "VoiceLoopComplete", "timestamp": 1700000001.0},
        {"event": "VoiceLoopComplete", "timestamp": 1700000002.0},
    ]}, "/timeline")
    _stub_perf(monkeypatch, {
        "turns": [{"ts": 0, "total_ms": 16000},
                  {"ts": 0, "total_ms": 15000}],
        "turn_count": 2,
        "avg_total_ms": 15500,
        "avg_stage_ms": {"llm_ttft_ms": 300},
        "best_total_ms": 15000,
        "worst_total_ms": 16000,
    })
    st._next["perf"] = 0.0          # force the gate open
    st._poll_perf()

    turns = st.get("turns")
    assert turns, "turns must survive the join (not be dropped as ts:0)"
    assert all(t.get("ts") for t in turns), (
        "every turn must carry a real epoch, got "
        f"{[t.get('ts') for t in turns]}"
    )
    assert [t["ts"] for t in turns] == [1700000001.0, 1700000002.0]


def test_no_timeline_leaves_ts0_turns_unpublished(monkeypatch) -> None:
    """Without /timeline there is no honest epoch — publish n/a, not ts:0."""
    st = _mk()
    st._set("timeline", {}, "/timeline")
    _stub_perf(monkeypatch, {
        "turns": [{"ts": 0, "total_ms": 16000}],
        "turn_count": 1,
        "avg_total_ms": 16000,
        "avg_stage_ms": {},
    })
    st._next["perf"] = 0.0
    st._poll_perf()
    assert not st.get("turns"), (
        "a ts:0 turn is unmeasured — it must not be published as a turn"
    )


# ── L0.4: the reconcile invariant ──────────────────────────────────
def test_zero_means_unmeasured_becomes_none(monkeypatch) -> None:
    """0 is not a measurement for avg_total_ms — it is 'no completed turn'."""
    st = _mk()
    _stub_perf(monkeypatch, {
        "turns": [], "turn_count": 0, "avg_total_ms": 0,
        "avg_stage_ms": {}, "best_total_ms": 0, "worst_total_ms": 0,
    })
    st._next["perf"] = 0.0
    st._poll_perf()
    assert st.get("e2e_ms") is None, "avg_total_ms=0 must render as n/a"
    assert st.get("best_ms") is None, "best=0 must render as n/a"
    assert st.get("worst_ms") is None, "worst=0 must render as n/a"


def test_failed_health_probe_yields_none_latency() -> None:
    """A failed /health probe has no latency — None, never 0."""
    st = _mk()
    st._set("api_ms", None, "/health")
    assert st.get("api_ms") is None
    assert st.text("api_ms", unit="ms") == "n/a"


def test_every_published_metric_has_source_and_age() -> None:
    """L0.4: {value, source, age_s} — the reconcile contract."""
    st = _mk()
    st._set("stats", {"x": 1}, "/stats")
    m = st.metric("stats")
    assert m.source == "/stats"
    assert m.value == {"x": 1}
    assert m.t > 0.0
    assert st.age("stats") < 1.0


def test_unmeasured_metric_is_unmeasured() -> None:
    st = _mk()
    assert st.has("never_polled") is False
    assert st.get("never_polled") is None
    assert st.metric("never_polled").t == 0.0
    assert st.age("never_polled") == math.inf
    assert st.text("never_polled") == "n/a"


def test_text_never_writes_bare_zero() -> None:
    """The reconcile invariant: None ⇒ n/a; a real 3 ⇒ '3' + unit."""
    st = _mk()
    st._set("m", None, "/x")
    assert st.text("m", unit="ms") == "n/a"
    st._set("m", 3, "/x")
    assert st.text("m", unit="ms") == "3ms"


def _stub_stats(monkeypatch, payload: dict) -> None:
    """Make ENGINE.stats() return the fixture (the poller re-fetches)."""
    monkeypatch.setattr(store_mod.ENGINE, "stats", lambda: payload)


def test_llm_metrics_derive_from_measured_ports(monkeypatch) -> None:
    """llm_up/omni_up read /stats' own port probes (:8081/:20128) — the
    dash LLM chip resolves local/omni against measurement, not a guess."""
    st = _mk()
    _stub_stats(monkeypatch, {"ports": {"8081": True, "20128": False}})
    st._next["stats"] = 0.0
    st._poll_stats()
    assert st.get("llm_up") is True
    assert st.get("omni_up") is False


def test_unmeasured_llm_ports_stay_none(monkeypatch) -> None:
    """No ports block => llm_up/omni_up are n/a — a missing measurement
    must not mark an LLM down (the F8 body/header lesson)."""
    st = _mk()
    _stub_stats(monkeypatch, {"capture": {}})
    st._next["stats"] = 0.0
    st._poll_stats()
    assert st.get("llm_up") is None and st.get("omni_up") is None


def test_stats_floor_gates_refetch() -> None:
    """One poller: a second refresh inside the floor makes no extra call."""
    st = _mk()
    st._next["stats"] = 0.0
    assert st._hit("stats") is True
    assert st._hit("stats") is False, (
        "second hit inside the 0.9s floor must be gated"
    )


def test_singleton_exists() -> None:
    assert STORE is not None
    assert hasattr(STORE, "refresh")
    assert hasattr(STORE, "ensure")
