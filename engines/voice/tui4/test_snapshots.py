"""P15 snapshot gate — pytest-textual-snapshot golden layer.

One SVG golden per page at 120x40 (RESEARCH §4.2). Determinism comes
from four layers:
  1. TUI4_FROZEN=1 — app skips clock/health/shimmer timers, core skips
     its 30fps tick, doctor skips the live recheck sweep, topbar clock
     renders 00:00:00.
  2. Canned ENGINE payloads — every engine accessor returns fixed data
     (latency, vram, events, memory…). No live SoVITS/pocket/parakeet
     noise inside goldens; the telemetry layout is still exercised.
  3. run_before freeze walk — stops every remaining repeating timer
     (pages' own polls) before the frame is captured.
  4. Frozen time.time() — memory's timeline stamps/ages (and any other
     clock reader) are pinned, so goldens can't drift with the wall.

Goldens: engines/voice/tui4/__snapshots__/
Regenerate AFTER eyeballing the HTML report (snapshot_report.html):
    TUI4_FROZEN=1 python -m pytest test_snapshots.py --snapshot-update
    python -m pytest test_snapshots.py            # regression gate
"""
from __future__ import annotations

import contextlib
import os
import time

import pytest

# must be set BEFORE StarlightApp construction (read at on_mount)
os.environ.setdefault("TUI4_FROZEN", "1")

from engines.voice.tui4 import engine as engine_mod  # noqa: E402
from engines.voice.tui4.app import StarlightApp  # noqa: E402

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

# memory's recency labels compute (now - ts): a fixed ts: 0 epoch stamp
# rendered "20716d" and drifted the memory golden EVERY DAY (20709d in
# the stale golden = captured a week prior). Freeze BOTH columns: fixed
# epoch stamps (stable HH:MM:SS) + a frozen time.time() in the fixture
# (stable "just now" age + stable activity-graph bucket counts).
_T0 = 1750000000.0

# ── canned engine payloads ────────────────────────────────────────
# Fixed shapes straight from the DebugHandler contracts (engine.py).
# Any accessor not listed here raises EngineOffline → UI renders its
# documented degraded path, which is exactly what we want to freeze.
_CANNED = {
    "health": {"status": "ok", "running": True},
    "stats": {"capture": {"device": "PCH", "rms": 0.21, "peak": 0.44},
              "vad": {"enabled": True, "confidence": 0.0, "is_speaking": False},
              "wake": {"active": True},
              "live_asr": {"active": True, "partial": "hello"},
              "worker_speaking": False, "persona": "moonlight",
              "vad_telemetry": {"backend": "omnivad (NCNN)"}},
    "mic": {"current": "PCH", "inputs": ["PCH"],
            "levels": {"rms": 0.21, "peak": 0.44}},
    "events": {"events": [
        {"event": "wake", "timestamp": 0, "data": {"word": "moonlight"}},
        {"event": "asr_partial", "timestamp": 1, "data": {"text": "hi"}},
        {"event": "tts_start", "timestamp": 2, "data": {"chars": 12}},
    ], "count": 3},
    # real /memory shape (verified :8760) — turns_per_persona actually
    # counts MESSAGES (voice_loop._SHARED_HISTORY), the key name lies.
    "memory": {"loaded": True,
               "turns_per_persona": {"moonlight": 52, "zero_two": 23},
               "total_msgs": 75, "log_entries": 2045},
    # F7 canned bus payloads — shapes verified against live :8771 so the
    # golden exercises the real code paths without reading the real vault.
    "bus_graph": {"nodes": [
        {"id": "Wiki/Projects/moonlight-tts", "title": "moonlight-tts",
         "region": "Projects", "links": 7, "indeg": 11, "mtime": _T0},
        {"id": "Wiki/Memories/user-prefs", "title": "user-prefs",
         "region": "Memories", "links": 3, "indeg": 5, "mtime": _T0},
        {"id": "Wiki/Concepts/vad-state-truth",
         "title": "vad-state-truth", "region": "Concepts", "links": 2,
         "indeg": 2, "mtime": _T0}],
        "edges": [{"source": "Wiki/log",
                   "target": "Wiki/Projects/moonlight-tts"}]},
    "bus_recent": {"count": 2, "entries": [
        {"ts": "2026-09-24 01:22", "title": "Fixed: Falling Star vault",
         "desc": "five root causes on the homepage animation"},
        {"ts": "2026-09-20 18:05", "title": "TUI4 F6 doctor rebuild",
         "desc": "single source of truth for flap/recovered"}]},
    "bus_search": ("→ Voice Loop Build 2026 08 09 (log) — "
                   "Wiki/Logs/voice-loop-build-2026-08-09.md\n"
                   "  → Moonlight Platform Architecture (concept) — "
                   "Wiki/Concepts/moonlight-platform-architecture.md"),
    # Only F7 reads ENGINE.timeline (verified by grep), so this payload is
    # the golden for turn-grouping + burst-collapse: one full turn
    # (wake→start→verify→command→complete, transcript+response+latency),
    # then a 4× WakeDetected burst that must render as one ×4 row.
    "timeline": {"timeline": [
        {"ts": _T0, "event": "WakeDetected",
         "data": {"persona": "moonlight", "confidence": 0.5}},
        {"ts": _T0 + 1, "event": "VoiceLoopStart",
         "data": {"persona": "moonlight", "audio_duration": 2.1}},
        {"ts": _T0 + 2, "event": "SpeakerVerified",
         "data": {"score": 0.8869101405143738, "cached": True}},
        {"ts": _T0 + 3, "event": "CommandReady", "data": {"duration": 2.0}},
        {"ts": _T0 + 4, "event": "VoiceLoopComplete",
         "data": {"transcript": "are you awake",
                  "response": "always, darling",
                  "latency": 5.207,
                  "stage_ms": {"asr_ms": 540, "llm_ttft_ms": 4022}}},
        {"ts": _T0 + 5, "event": "WakeDetected",
         "data": {"persona": "moonlight", "confidence": 0.6}},
        {"ts": _T0 + 6, "event": "WakeDetected",
         "data": {"persona": "moonlight", "confidence": 0.7}},
        {"ts": _T0 + 7, "event": "WakeDetected",
         "data": {"persona": "moonlight", "confidence": 0.8}}]},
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

    def vad_debug(self) -> dict:
        # dash's gate row calls this every poll — must degrade the same
        # way as live-offline ({} → 'unknown' backend) or the frozen
        # golden would hit the REAL engine over HTTP when it's running.
        raise engine_mod.EngineOffline("canned engine")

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

    # F7 reads the orchestrator through bus.py, not ENGINE — patch that
    # module's transport instead (see _canned_engine fixture).


@pytest.fixture(autouse=True)
def _canned_engine(monkeypatch):
    canned = _CannedEngine()
    # pages bind the name at import (`from ..engine import ENGINE`) —
    # patching engine_mod.ENGINE alone would leave every page live.
    # doctor's late inside-function import resolves via engine_mod.
    import engines.voice.tui4.app as _app
    import engines.voice.tui4.bus as _bus
    import engines.voice.tui4.pages.chat as _chat
    import engines.voice.tui4.pages.dash as _dash
    import engines.voice.tui4.pages.memory as _memory
    import engines.voice.tui4.pages.miclab as _miclab
    import engines.voice.tui4.pages.settings as _settings
    import engines.voice.tui4.pages.workers as _workers
    for mod in (_app, _chat, _dash, _memory, _miclab, _settings, _workers,
                engine_mod):
        monkeypatch.setattr(mod, "ENGINE", canned, raising=False)
    # F7 reads the orchestrator (:8771) through bus.py — stub its three
    # transports with canned payloads so the golden exercises the real
    # parse/layout code without touching the live vault.
    monkeypatch.setattr(_bus, "graph",
                        lambda: dict(_CANNED["bus_graph"]))
    monkeypatch.setattr(_bus, "recent",
                        lambda limit=12: dict(_CANNED["bus_recent"]))
    monkeypatch.setattr(_bus, "search",
                        lambda q: {"query": q,
                                   "results": _CANNED["bus_search"]})
    # memory/workers rows embed LIVE `systemctl --user is-active` state —
    # any unit changing on the host (e.g. a device-switch test) re-broke
    # those goldens. Freeze them: every unit reads "active" in frozen mode.
    class _R:
        stdout = "active\n"
    monkeypatch.setattr("subprocess.run",
                        lambda *a, **k: _R())
    # memory timeline renders wall-clock stamps + recency ages from
    # time.time(); without this, "just now" decays minute-by-minute and
    # the ACTIVITY graph buckets slide — same drift family as the old
    # ts:0 "20716d" bug. Freeze the clock for the whole test module.
    monkeypatch.setattr(time, "time", lambda: _T0 + 1.0)


def _freeze(app: StarlightApp) -> None:
    """Stop every repeating timer in the app AND all mounted widgets.

    MessagePump._timers is a WeakSet[Timer]; Timer.stop() is sync in 0.89.
    Without this the pages' own polls mutate text between runs.
    """
    for pump in [app, *app.walk_children()]:
        for timer in list(getattr(pump, "_timers", ())):
            timer.stop()
            pump._timers.discard(timer)


def _pre_freeze(pilot) -> None:
    """One deterministic DashPage._poll() BEFORE the timer freeze.

    The vad-gate row (and chips / event feed / panels) render only inside
    _poll(); with no tick before _freeze() the dash golden captured the
    compose-only frame and the FireRed gate row stayed invisible. The
    canned engine makes this poll byte-stable (fixed stats payload, frozen
    clock), so it puts the live-looking gate row under golden protection
    without adding flake.
    """
    with contextlib.suppress(Exception):  # poll must never break the frame
        pilot.app.query_one("#page-dash")._poll()
    # Item-1: chat's live turn-state line (#chat-turn) also renders only
    # inside _poll(); one canned-engine poll puts it under golden
    # protection the same way (fixed payloads + frozen clock = stable).
    with contextlib.suppress(Exception):
        pilot.app.query_one("#page-chat")._poll()
    _freeze(pilot.app)


@pytest.mark.parametrize("name,key", PAGES, ids=[n for n, _ in PAGES])
def test_page_golden(snap_compare, name: str, key: str) -> None:
    app = StarlightApp(no_login=True)
    assert snap_compare(
        app,
        press=[key, "_"],
        terminal_size=(120, 40),
        run_before=lambda pilot: _pre_freeze(pilot),
    )
