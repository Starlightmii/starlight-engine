"""P15 snapshot gate — pytest-textual-snapshot golden layer.

One SVG golden per page at 120x40 (RESEARCH §4.2). Determinism comes
from three layers:
  1. TUI4_FROZEN=1 — app skips clock/health/shimmer timers, core skips
     its 30fps tick, doctor skips the live recheck sweep, topbar clock
     renders 00:00:00.
  2. Canned ENGINE payloads — every engine accessor returns fixed data
     (latency, vram, events, memory…). No live SoVITS/pocket/parakeet
     noise inside goldens; the telemetry layout is still exercised.
  3. run_before freeze walk — stops every remaining repeating timer
     (pages' own polls) before the frame is captured.

Goldens: engines/voice/tui4/__snapshots__/
Regenerate AFTER eyeballing the HTML report (snapshot_report.html):
    TUI4_FROZEN=1 python -m pytest test_snapshots.py --snapshot-update
    python -m pytest test_snapshots.py            # regression gate
"""
from __future__ import annotations

import os

import pytest

# must be set BEFORE StarlightApp construction (read at on_mount)
os.environ.setdefault("TUI4_FROZEN", "1")

from engines.voice.tui4.app import StarlightApp  # noqa: E402
from engines.voice.tui4 import engine as engine_mod  # noqa: E402

from pytest_textual_snapshot import snap_compare  # noqa: E402

PAGES = [
    ("dash", "f1"),
    ("chat", "f2"),
    ("workers", "f3"),
    ("miclab", "f4"),
    ("settings", "f5"),
    ("doctor", "f6"),
    ("memory", "f7"),
    ("stt", "f8"),
]

# ── canned engine payloads ────────────────────────────────────────
# Fixed shapes straight from the DebugHandler contracts (engine.py).
# Any accessor not listed here raises EngineOffline → UI renders its
# documented degraded path, which is exactly what we want to freeze.
_CANNED = {
    "health": {"status": "ok", "running": True},
    "stats": {"capture": {"device": "PCH", "rms": 0.21, "peak": 0.44},
              "vad": True, "wake": {"active": True},
              "live_asr": {"active": True, "partial": "hello"},
              "worker_speaking": False, "persona": "moonlight"},
    "mic": {"current": "PCH", "inputs": ["PCH"],
            "levels": {"rms": 0.21, "peak": 0.44}},
    "events": {"events": [
        {"event": "wake", "timestamp": 0, "data": {"word": "moonlight"}},
        {"event": "asr_partial", "timestamp": 1, "data": {"text": "hi"}},
        {"event": "tts_start", "timestamp": 2, "data": {"chars": 12}},
    ], "count": 3},
    "memory": {"facts": [{"k": "name", "v": "Starlight"}], "count": 1},
    "timeline": {"timeline": [
        {"ts": 0, "event": "boot"}, {"ts": 1, "event": "wake"}]},
    "whoami": {"persona": "moonlight"},
    "sysmon": {"cpu": 12, "ram": 40, "vram": 3.1},
    "heartbeat": {"beat": 1},
}


class _CannedEngine(engine_mod.EngineClient):
    """ENGINE stand-in: explicit overrides (a __getattr__ trick would
    never fire — the real methods exist on the base class). Canned
    payloads for known surfaces; EngineOffline for everything else,
    which drives the pages' documented degraded renders."""

    def health(self) -> dict:
        return dict(_CANNED["health"])

    def stats(self) -> dict:
        return dict(_CANNED["stats"])

    def mic(self) -> dict:
        return dict(_CANNED["mic"])

    def events(self) -> dict:
        return dict(_CANNED["events"])

    def memory(self) -> dict:
        return dict(_CANNED["memory"])

    def timeline(self) -> dict:
        return dict(_CANNED["timeline"])

    def whoami(self) -> dict:
        return dict(_CANNED["whoami"])

    def sysmon(self) -> dict:
        return dict(_CANNED["sysmon"])

    def heartbeat(self) -> dict:
        return dict(_CANNED["heartbeat"])

    def skills(self) -> dict:
        raise engine_mod.EngineOffline("canned engine")

    def tools(self) -> dict:
        raise engine_mod.EngineOffline("canned engine")

    def agents(self) -> dict:
        raise engine_mod.EngineOffline("canned engine")

    def tts_playing(self) -> bool:
        return False

    def chat(self, *a, **k) -> dict:
        raise engine_mod.EngineOffline("canned engine")


@pytest.fixture(autouse=True)
def _canned_engine(monkeypatch):
    canned = _CannedEngine()
    # pages bind the name at import (`from ..engine import ENGINE`) —
    # patching engine_mod.ENGINE alone would leave every page live.
    # doctor's late inside-function import resolves via engine_mod.
    import engines.voice.tui4.app as _app
    import engines.voice.tui4.pages.chat as _chat
    import engines.voice.tui4.pages.dash as _dash
    import engines.voice.tui4.pages.memory as _memory
    import engines.voice.tui4.pages.miclab as _miclab
    import engines.voice.tui4.pages.settings as _settings
    import engines.voice.tui4.pages.workers as _workers
    for mod in (_app, _chat, _dash, _memory, _miclab, _settings, _workers,
                engine_mod):
        monkeypatch.setattr(mod, "ENGINE", canned, raising=False)
    # settings/workers rows embed LIVE `systemctl --user is-active` state —
    # any unit changing on the host (e.g. a device-switch test) re-broke
    # those goldens. Freeze them: every unit reads "active" in frozen mode.
    class _R:
        stdout = "active\n"
    monkeypatch.setattr("subprocess.run",
                        lambda *a, **k: _R())


def _freeze(app: StarlightApp) -> None:
    """Stop every repeating timer in the app AND all mounted widgets.

    MessagePump._timers is a WeakSet[Timer]; Timer.stop() is sync in 0.89.
    Without this the pages' own polls mutate text between runs.
    """
    for pump in [app, *app.walk_children()]:
        for timer in list(getattr(pump, "_timers", ())):
            timer.stop()
            pump._timers.discard(timer)


@pytest.mark.parametrize("name,key", PAGES, ids=[n for n, _ in PAGES])
def test_page_golden(snap_compare, name: str, key: str) -> None:
    app = StarlightApp(no_login=True)
    assert snap_compare(
        app,
        press=[key, "_"],
        terminal_size=(120, 40),
        run_before=lambda pilot: _freeze(pilot.app),
    )
