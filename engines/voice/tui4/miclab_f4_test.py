"""F4 mic lab contract tests — the posed frame (2026-07-21).

The F4 panel is the one page whose data used to come from the
MACHINE: the take board was the real `*.score.json` sidecars in
~/.hermes/…/miclab/, the pool count was the real training pool, and
the record card was whatever the engine's mode happened to be (idle).
So the golden changed whenever a take was recorded, and no frame could
be posed mid-record the way the kit's goal-04 is.

The page is now payload-driven: `STORE["miclab"]` poses a session, and
with no payload the engine stays the truth. These tests pin both paths:
  * posed — the countdown, the take counter, the take board, the wake
    bars, the dataset row and the mic row all follow the payload;
  * live  — with no payload the page still reads the engine and never
    invents a session (no countdown, no takes, no pool).
"""
from __future__ import annotations

import asyncio
import os

import pytest

os.environ.setdefault("TUI4_FROZEN", "1")

from engines.voice.tui4.app import StarlightApp  # noqa: E402
from engines.voice.tui4.kitwidgets import ThresholdBars  # noqa: E402
from engines.voice.tui4.store import STORE  # noqa: E402
from engines.voice.tui4.test_snapshots import (  # noqa: E402
    _CANNED, _patch_canned_engine)

# the kit's demo session (goal-04): a record in progress
_POSED = {
    "word": "moonlight",
    "state": {"mode": "record", "countdown": 3, "done": 5, "target": 8},
    "takes": [
        {"name": "light_006", "dur": 4.1, "gate": 0.99, "score": 0.91,
         "ok": True},
        {"name": "light_005", "dur": 4.1, "gate": 1.00, "score": 0.98,
         "ok": True},
        {"name": "light_003", "dur": 10.5, "gate": 1.00, "score": 1.00,
         "ok": True},
        {"name": "light_002", "dur": 8.2, "gate": 1.00, "score": 1.00,
         "ok": True},
        {"name": "light_001", "dur": 3.9, "gate": 0.48, "score": 0.31,
         "ok": False},
    ],
    "pool": 112,
    "ready": 112,
    "autotune": "autotuned 30%",
    "env": [0.0, 0.4, 0.8, 0.2, 0.0],
}


@pytest.fixture(name="_canned_engine")
def _canned_engine_fixture(monkeypatch):
    """The golden harness's canned engine — the same payloads the
    goldens use, so the F4 frame here is the golden frame."""
    _patch_canned_engine(monkeypatch)


def _kv(page):
    """The wake-models card's KV rows as plain text."""
    return {r[0]: r[1] for r in page.query_one("#models-kv").rows}


def _snapshot(page):
    """Everything the F4 frame asserts on, in one dict."""
    bars = page.query_one(ThresholdBars)
    cd = page.query_one("#countdown")
    return {
        "countdown_visible": cd.display,
        "countdown_text": str(cd._value),
        "record_subtitle": page.query_one("#lab-left").border_subtitle,
        "take_rows": page.query_one("#takes").row_count,
        "takes_subtitle": page.query_one("#takes-card").border_subtitle,
        "scope_samples": list(page.query_one("#lab-scope").samples),
        "wake": {r[0]: (r[1], r[2]) for r in bars.rows},
        "kv": _kv(page),
    }


async def _frame(payload):
    """Boot the app, pose `payload` (None = the live path), F4, snapshot."""
    app = StarlightApp(no_login=True)
    async with app.run_test(size=(150, 44)) as pilot:
        await pilot.pause(0.3)
        STORE._set("miclab", dict(payload) if payload else {}, "test")
        STORE._set("stats", dict(_CANNED["stats"]), "test")
        page = pilot.app.query_one("#page-miclab")
        page.display = True
        page._refresh()
        await pilot.pause(0.1)
        return _snapshot(page)


def test_posed_frame_shows_the_kits_mid_record_session(_canned_engine):
    snap = asyncio.run(_frame(_POSED))
    # the countdown is VISIBLE — it is the block the kit's frame is built
    # around (it used to be hidden at cd==0, which slid the whole scope
    # up five rows and left the card short)
    assert snap["countdown_visible"] is True
    assert "3" in snap["countdown_text"]
    # the record card names the session
    assert snap["record_subtitle"] == "take 5 of 8 · esc cancel"
    # the take board: five rows, one of them failing
    assert snap["take_rows"] == 5
    assert snap["takes_subtitle"].startswith("4/5 pass")
    # the scope carries the posed envelope, not a flat line
    assert len(snap["scope_samples"]) == len(_POSED["env"])
    assert len(set(snap["scope_samples"])) > 1


def test_posed_frame_fills_the_wake_bars(_canned_engine):
    snap = asyncio.run(_frame(_POSED))
    assert snap["wake"]["moonlight"] == (0.18, 0.22)
    assert snap["wake"]["zero_two"] == (0.05, 0.08)


def test_posed_frame_states_the_dataset_and_the_mic(_canned_engine):
    snap = asyncio.run(_frame(_POSED))
    assert snap["kv"].get("dataset") == "112 wavs · ready"
    # the mic row carries the AUTOTUNE (the kit's fact); our engine
    # applies an ALSA capture %, not a dB gain
    assert snap["kv"].get("mic") == "PCH · autotuned 30%"


def test_live_path_reads_the_engine_and_invents_nothing(_canned_engine):
    snap = asyncio.run(_frame(None))
    # no payload → no posed session: no countdown, and no invented pool
    assert snap["countdown_visible"] is False
    assert "esc cancel" in snap["record_subtitle"]
    assert "wavs" in snap["kv"].get("dataset", "")
    # the mic row still says something true about the mic
    assert snap["kv"].get("mic", "").startswith(("PCH", "—"))


def test_dataset_row_reads_ready_when_the_whole_pool_is_ready():
    from engines.voice.tui4.pages.miclab import MicLabPage

    class _Fake:
        """Stands in for the engine: the pool is measured, not posed."""
        word = "moonlight"
        mode = "menu"
        lines: list = []

        def _pool_count(self):
            return 112

        def _ready_count(self):
            return 112

    class _Partial(_Fake):
        def _ready_count(self):
            return 4

    page = MicLabPage.__new__(MicLabPage)   # no app needed for the rule
    page._autotune = ""
    assert page._dataset_line(_Fake(), {}) == "112 wavs · ready"
    assert page._dataset_line(_Partial(), {}) == "112 wavs · 4 ready"
