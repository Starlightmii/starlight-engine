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
from contextlib import ExitStack, contextmanager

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
    from engines.voice.tui4.store import STORE as canonical
    from .store import STORE as local

    # Pytest may collect the relative tests as voice.tui4. The two import
    # paths then have independent globals in the same Python process.
    with ExitStack() as stack:
        stack.enter_context(_saved_store(canonical))
        if canonical is not local:
            stack.enter_context(_saved_store(local))
        yield


@contextmanager
def _saved_store(STORE):
    with STORE._lock:
        saved = dict(STORE._m)
        saved_next = dict(STORE._next)
        saved_hits = dict(STORE.hits)
        saved_gen = STORE._gen
    try:
        yield
    finally:
        with STORE._lock:
            STORE._m.clear()
            STORE._m.update(saved)
            # Restore the refresh throttle with the cache it governs.
            STORE._next.clear()
            STORE._next.update(saved_next)
            STORE.hits.clear()
            STORE.hits.update(saved_hits)
            STORE._gen = saved_gen
