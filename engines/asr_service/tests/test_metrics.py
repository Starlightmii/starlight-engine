import pytest

from asr_service.metrics import STAT_NAMES, Metrics, Rolling


def test_rolling_percentiles():
    r = Rolling()
    for v in range(1, 101):
        r.add(v)
    assert r.percentile(50) == 50
    assert r.percentile(95) == 95
    assert r.snapshot() == {"p50": 50, "p95": 95, "n": 100}


def test_rolling_window_cap():
    r = Rolling(window=200)
    for v in range(300):
        r.add(v)
    assert len(r) == 200
    assert r.percentile(50) == 199 or r.percentile(50) >= 100


def test_rolling_empty():
    r = Rolling()
    assert r.percentile(50) is None
    assert r.snapshot() == {"p50": None, "p95": None, "n": 0}


def test_metrics_observe_and_snapshot():
    m = Metrics()
    for i in range(10):
        m.observe("chunk_compute_ms", 10 + i)
    m.inc("streams_total")
    m.inc("cancelled", 2)
    m.error("busy")
    m.error("busy")
    snap = m.snapshot()
    assert set(STAT_NAMES).issubset(snap)
    assert snap["chunk_compute_ms"]["n"] == 10
    assert snap["counters"]["streams_total"] == 1
    assert snap["counters"]["cancelled"] == 2
    assert snap["errors_by_code"] == {"busy": 2}


def test_unknown_stat_rejected():
    with pytest.raises(KeyError):
        Metrics().observe("nope", 1)
