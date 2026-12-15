"""Golden-stability gate.

pytest loads this conftest BEFORE any test module, so
TUI4_FROZEN is guaranteed set before the first
`import engines.voice.tui4` — which matters because the
package __init__ pulls in app -> every page, and
pages/settings.py captures `_FROZEN` at import time.

Without this, a test file that imports the tui4 package
first (e.g. test_store_l0.py) would import settings.py
with TUI4_FROZEN unset, flipping `_FROZEN=False` and
making `_vs()` hit the live :9880 — the settings golden
then drifts (real voice states ≠ frozen config).
"""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("TUI4_FROZEN", "1")


@pytest.fixture(autouse=True)
def _isolated_store():
    """Snapshot/restore the global STORE around every test.

    `STORE` is a module-level singleton, so a test that seeds it with
    `_set("stats", ...)` leaves that value for every later test — the
    F2 chat tests did exactly that and the dash golden (which renders
    the VAD/ASR state) drifted whenever the full suite ran in one
    process. Restoring `_m` wholesale after each test keeps file order
    from mattering, the same way the MonkeyPatch fixture does.
    """
    from engines.voice.tui4.store import STORE

    with STORE._lock:
        saved = dict(STORE._m)
        saved_next = dict(STORE._next)
        saved_hits = dict(STORE.hits)
        saved_gen = STORE._gen
    yield
    with STORE._lock:
        STORE._m.clear()
        STORE._m.update(saved)
        # `_next` must travel with `_m`: ensure() reads the throttle first,
        # so restoring the values alone would make the next page read
        # `get(key)` from an EMPTY store (the F7 vault tile read "—").
        STORE._next.clear()
        STORE._next.update(saved_next)
        STORE.hits.clear()
        STORE.hits.update(saved_hits)
        STORE._gen = saved_gen
