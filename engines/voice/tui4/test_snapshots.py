"""P15 snapshot gate — pytest-textual-snapshot golden layer.

One SVG golden per page at 120x40, plus compact and modal views. Determinism comes
from four layers:
  1. TUI4_FROZEN=1 — app skips clock/health/shimmer timers, core skips
     its 30fps tick, doctor skips the live recheck sweep, topbar clock
     renders a fixed time.
  2. Canned ENGINE payloads — every engine accessor returns fixed data
     (latency, vram, events, memory…). No live SoVITS/pocket/parakeet
     noise inside goldens; the telemetry layout is still exercised.
  3. run_before freeze walk — stops every remaining repeating timer
     (pages' own polls) before the frame is captured.
  4. Frozen time.time() — memory's timeline stamps/ages (and any other
     clock reader) are pinned, so goldens can't drift with the wall.

Goldens: engines/voice/tui4/__snapshots__/
Regenerate AFTER eyeballing the HTML report (snapshot_report.html).
Run from the REPO ROOT with the repo on PYTHONPATH — a pytest run from inside
tui4/ fails with ModuleNotFoundError: No module named 'engines'.

    cd <repo root>
    PYTHONPATH=$PWD TUI4_FROZEN=1 python -m pytest \
        engines/voice/tui4/test_snapshots.py --snapshot-update
    PYTHONPATH=$PWD python -m pytest \
        engines/voice/tui4/test_snapshots.py        # regression gate
"""
from __future__ import annotations

import contextlib
import math
import os
import random
import time

import pytest

# must be set BEFORE StarlightApp construction (read at on_mount)
os.environ.setdefault("TUI4_FROZEN", "1")

from . import engine as engine_mod  # noqa: E402
from .app import FROZEN_NOW, StarlightApp  # noqa: E402
from .pages.history import HistorySearchScreen  # noqa: E402
from .store import STORE  # noqa: E402
from textual.widgets import Input  # noqa: E402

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
#
# The epoch is the APP's frozen instant (FROZEN_NOW) — the header clock,
# the event stamps and the message times then all read as one moment.
_T0 = FROZEN_NOW

# ── the kit's demo session (kit demo_data.D.TURNS / D.CHAT) ─────────
# (at-offset, heard, her reply, asr ms, llm ttft ms, tts ms, audio ms)
# The `audio` lane is the residual: our code computes it from the
# end-to-end latency, so the latency here is the FULL total
# (asr+llm+tts+audio) and the lanes still sum to it.
_KIT_TURNS = [
    (0, "hey hi",
     "Hey. I'm still here too, always. What are we doing tonight?",
     31, 702, 388, 62),
    (9, "I want to make it.", None, 28, 655, 301, 55),
    (16, "what are you doing",
     "Waiting for you to say something interesting, darling. You took your time.",
     44, 6820, 640, 90),
    (24, "what are you doing?", None, 24, 687, 290, 48),
    (36, "he did, what are you doing?", None, 38, 1210, 420, 61),
    (50, "say it again. i like how you sound",
     "Fine — but only because you asked nicely. I like how you sound too.",
     41, 598, 276, 52),
]


def _kit_events() -> list[dict]:
    """The kit's demo session as the engine's event ring."""
    out: list[dict] = []
    for off, heard, her, asr, llm, tts, audio in _KIT_TURNS:
        if not her:
            # a turn she did not answer: it is in the engine's turn log
            # (/perf — where the F1 waterfall reads it from) and NOT in
            # the conversation ring. The kit's demo session is the same:
            # three exchanges, six turns on the dashboard.
            continue
        total = asr + llm + tts + audio
        if True:
            # the ring is the CONVERSATION (the kit's D.CHAT): the
            # exchanges she answered. The turns she did not answer are
            # voice-path turns — they live in the engine's turn log
            # (/perf), which is where the F1 waterfall reads them from.
            out.append({"event": "ChatText", "timestamp": _T0 + off,
                        "data": {"text": heard}})
            # her reply lands when the LLM finished — the kit's own chat
            # times say so (you 22:24:30 -> her 22:24:37 = the 6.82 s
            # llm stage), and the transcript reads like a real session
            out.append({"event": "ReplyText",
                        "timestamp": _T0 + off + round(llm / 1000.0),
                        "data": {"text": her}})
        out.append({"event": "VoiceLoopComplete", "timestamp": _T0 + off + 2,
                    "data": {"transcript": heard, "response": her or "",
                             "latency": total / 1000.0,
                             "stage_ms": {"asr_ms": asr, "llm_ttft_ms": llm,
                                          "tts_first_sentence_ms": tts}}})
    return out


def _kit_perf() -> dict:
    """The same session as the engine's /perf payload (turn_count + the
    rolling averages the store publishes)."""
    turns = [{"ts": _T0 + off + 2,
              "transcript": heard,
              "total_ms": asr + llm + tts + audio,
              "stage_ms": {"asr_ms": asr, "llm_ttft_ms": llm,
                           "tts_first_sentence_ms": tts}}
             for off, heard, _h, asr, llm, tts, audio in _KIT_TURNS]
    totals = [t["total_ms"] for t in turns]
    avg = {}
    for key in ("asr_ms", "llm_ttft_ms", "tts_first_sentence_ms"):
        vals = [t["stage_ms"][key] for t in turns]
        avg[key] = round(sum(vals) / len(vals))
    return {"turns": turns, "turn_count": len(turns), "avg_stage_ms": avg,
            "avg_total_ms": round(sum(totals) / len(totals)),
            "best_total_ms": min(totals), "worst_total_ms": max(totals),
            "system": {}}


def _kit_wave(n: int = 240, seed: int = 3) -> list[float]:
    """The kit's demo waveform (demo_data.D.wave), unsigned.

    The F4 scope plots an ENVELOPE (the engine exposes an RMS, not PCM),
    so the shaped magnitude is what the frozen frame carries — a flat
    series draws a solid slab instead of a wave.
    """
    rnd = random.Random(seed)
    out = []
    for i in range(n):
        env = (max(0.0, math.sin(i / n * math.pi * 3.2)) ** 1.5
               * (0.35 + 0.65 * math.sin(i / n * math.pi)))
        out.append(env * (0.55 + 0.45 * rnd.random()))
    return out


# ── canned engine payloads ────────────────────────────────────────
# Fixed shapes straight from the DebugHandler contracts (engine.py).
# Any accessor not listed here raises EngineOffline → UI renders its
# documented degraded path, which is exactly what we want to freeze.

# The vault the F7 frame is posed against. The star map's DENSITY comes
# from the region counts (the Constellation widget draws a synthetic
# field from them — the nodes are the vault's own pages), so a 3-node
# mock drew five dots and a legend of three, and the frame read as an
# empty vault next to the reference. These counts mirror the kit's demo
# vault (demo_data.D.REGIONS: Skills 70 · Memories 120 · Projects 90 ·
# Logs 60 · Concepts 140).
_VAULT_REGIONS = (
    ("Skills", 70), ("Memories", 120), ("Projects", 90),
    ("Logs", 60), ("Concepts", 140),
)


def _vault_nodes() -> list[dict]:
    """The canned vault: one node per page, grouped by region."""
    out: list[dict] = []
    for region, count in _VAULT_REGIONS:
        for i in range(count):
            # the first page of a region is its hub (the most linked one);
            # every tenth page is a hub too — the rest are leaves, so the
            # "N pages · M hubs" count means something (the kit's demo
            # has 64 hubs among its 2110 pages).
            title = (f"{region.lower()}-overview" if i == 0
                     else f"{region.lower()}-{i:03d}")
            if i == 0:
                links, indeg = 28, count
            elif i % 10 == 0:
                links, indeg = 12, max(1, count // 10)
            else:
                links, indeg = 0, 0
            out.append({
                "id": f"Wiki/{region}/{title}",
                "title": title,
                "region": region,
                "links": links,
                "indeg": indeg,
                "mtime": _T0 - (i % 40) * 3600,
            })
    return out


def _kit_turns() -> list[dict]:
    """The reference session: five turns in the last 36 seconds, plus the
    rest of the hour behind them.

    The kit's F7 frame poses the History card with five turns (newest
    first: "He did, what are you doing?" … "hey hi" → "Hey. I'm still
    here too…") and an Activity curve behind them. Ours posed one turn,
    so the card read as an empty transcript and its columns were
    narrower than the reference's.
    """
    turns = [
        (0, "hey hi", "Hey. I'm still here too…", 5.2),
        (9, "I want to make it.", "", 1.1),
        (16, "What are you doing", "", 0.9),
        (24, "What are you doing?", "", 1.4),
        (36, "He did, what are you doing?", "", 2.1),
    ]
    out: list[dict] = []
    for off, said, reply, lat in turns:
        out.append({"ts": _T0 + off, "event": "WakeDetected",
                    "data": {"persona": "zero_two", "confidence": 0.99}})
        out.append({"ts": _T0 + off, "event": "VoiceLoopStart",
                    "data": {"persona": "zero_two", "audio_duration": 2.1}})
        out.append({"ts": _T0 + off + 1, "event": "CommandReady",
                    "data": {"duration": 2.0}})
        out.append({"ts": _T0 + off + 1, "event": "VoiceLoopComplete",
                    "data": {"transcript": said, "response": reply,
                             "latency": lat,
                             "stage_ms": {"asr_ms": 540,
                                          "llm_ttft_ms": 4022}}})
    # the rest of the session — the wakes and the ASR partials that fill
    # the Activity card's 60-minute buckets (the kit's demo has a busy
    # hour behind the five turns). They are NOT turn events, so the
    # History card still shows five rows. They are spread over the WHOLE
    # window (clustered in the last minute they collapsed into one bucket
    # and the sparkline read as a flat line with a solid block), and the
    # per-bucket count varies so the curve has shape.
    for b in range(30):
        base = _T0 - 3540 + b * 120
        for k in range(3 + (b * 7) % 6):
            out.append({"ts": base + k * 7, "event": "SpeechDetected",
                        "data": {"confidence":
                                 round(0.55 + (b % 5) * 0.09, 2)}})
    out.sort(key=lambda e: e["ts"])
    return out


_CANNED = {
    "health": {"status": "ok", "running": True},
    # The Hearing card's meters: the mic level + its peak hold (the kit's
    # 0.42 / 0.61) and the vad gate's confidence (the kit's 0.71). Both
    # mic numbers come off the engine's own scale.
    "providers": {"mode": "local", "configured": {"provider": "local",
                  "model": "Fixture 4B", "state": "online"}},
    "stats": {"uptime_s": 2580, "capture": {"device": "PCH", "rms": 0.42, "peak": 0.61},
              "llm_mode": "local", "asr_backend": "service", "tts_backend": "gsv_lite",
              "asr_endpoint": "ws://127.0.0.1:8780/v1/asr/stream",
              "tts_endpoint": "http://127.0.0.1:9880",
              "stt_session": {"active": True, "caption_turn": True},
              "activity": {"provider": {"provider": "local", "model": "Fixture 4B",
                           "local": {"model": "Fixture 4B", "context": 8192, "state": "online",
                                     "base_url": "http://127.0.0.1:8081/v1"}},
                           "assistant": {"notes": 3, "temporary": 0}, "active": []},
              "vad": {"enabled": True, "confidence": 0.71,
                      "is_speaking": False},
              # the F4 wake-model bars plot the live score against the
              # threshold — both come off the engine's own wake stats
              # (the thresholds are the engine's measured ones)
              "wake": {"active": True,
                       "last_scores": {"moonlight": 0.18, "zero_two": 0.05},
                       "threshold": {"moonlight": 0.22, "zero_two": 0.08}},
              "live_asr": {"active": True, "partial": "hello", "backend": "service",
                           "endpoint": "ws://127.0.0.1:8780/v1/asr/stream", "connected": True},
              "worker_speaking": False, "persona": "zero_two",
              # the engine's VAD is FireRed (its only VAD since
              # 2026-10-18) — the card names the PRODUCT, not the
              # library underneath it
              "vad_telemetry": {"backend": "FireRed"},
              # the Hearing card's two KV rows (kit goal-01: aec mode +
              # barge-in, verifier on + how many interrupts this session)
              "aec": {"enabled": True, "mode": "simple",
                      "reference_buffered": 480},
              "verifier": {"enabled": True, "threshold": 0.62,
                           "last_score": 0.886, "cache_seconds": 90},
              "barge_in": {"enabled": True, "is_playing": False,
                           "listen_for_interrupt": True,
                           "interrupt_count": 6},
              # GPU card truth (kit F1 demo numbers) + context floor.
              # "parts"/"hist" are what the live app reads from the GPU
              # itself (nvidia-smi + logs/vram.csv); frozen frames take
              # them from here so the golden can't depend on the host.
              "gpu": {"vram_used_gb": 4.3, "vram_total_gb": 6.0,
                      "util_pct": 8, "sample_age_s": 0.1,
                      "parts": [["llm", 1840], ["asr", 1302], ["tts", 1190]],
                      # the kit's demo util series (D.GPU_UTIL / 100) —
                      # 30 values into 28 cells: Textual's Sparkline
                      # SAMPLES, so a truncated series shifts the curve
                      "hist": [0.03, 0.02, 0.04, 0.30, 0.78, 0.91, 0.64,
                               0.22, 0.08, 0.04, 0.02, 0.02, 0.40, 0.85,
                               0.70, 0.18, 0.05, 0.03, 0.02, 0.06, 0.66,
                               0.94, 0.52, 0.12, 0.04, 0.03, 0.02, 0.02,
                               0.03, 0.02]},
              "kv": {"ctx_target": 8192},
              # the engine's own port map (F6 Ports card + the rail)
              "ports": {"8081": True, "8765": False,
                        "8771": True, "8780": True, "9880": True,
                        "9881": False, "9890": False, "20128": True}},
    "mic": {"current": "PCH", "inputs": ["PCH"],
            "levels": {"rms": 0.21, "peak": 0.44}},
    # F5 settings — the host's readings, pinned. The rows themselves are
    # code (the registry), but these values came from a config file, a
    # live probe or the saved persona: without pinning them the golden
    # changed whenever the machine did (the wake words, the TTS health,
    # the saved theme). The wake thresholds are the ENGINE's real ones
    # (0.22 / 0.08) — the frozen frame used to show the offline
    # fallback 0.30 and lost the "modified" badge.
    "settings": {
        "voice_moonlight": "on", "voice_zero_two": "on",
        "wake_moon": "0.22", "wake_zt": "0.08",
        "wake_words_ml": "moonlight, moon lite, moon light",
        "wake_words_zt": "zero two, zero2, 002, zero to, darling",
        "tts_dtype": "fp16", "tts_stream": "capable",
        "tts_backend": "gsv_lite", "tts_endpoint": "http://127.0.0.1:9880",
        "tts_health": "ok · 1 voice", "tts_alive": "on",
        "asr_device": "service · up", "asr_backend": "—",
        "asr_service_url": "—", "asr_legacy_ws": "—",
        "llm_mode": "—", "llm_device": "gpu", "llm_router_url": "—",
        "llm_local_url": "—", "llm_cloud_model": "—",
        "ui_theme": "starlight",
    },
    # F6 doctor — the memory-pressure trends. The kit's demo series
    # (demo_data.RAM_TREND / SWAP_TREND) shifted so the RAM curve ENDS at
    # the frozen host's 95% — the header says 95%, so the card must not
    # draw a curve that tops out at 81%. Without a series the Sparkline
    # had a single point, which normalises to a solid "100%" bar.
    "doctor": {
        "ram": 95,
        "ram_trend": [76, 77, 79, 80, 82, 84, 85, 87, 89, 91, 93, 95],
        "swap_trend": [40, 43, 47, 50, 53, 56, 59, 62, 65, 67, 69, 71],
        "swap": 71,
    },
    # F4 mic lab — the kit's demo session (goal-04): a record in progress
    # (countdown 3, take 5 of 8), the graded take board (4 pass, 1 fail),
    # the wake models' live scores and the shaped scope envelope.
    # Without it the F4 frame read the MACHINE
    # (~/.hermes/…/miclab/*.score.json + the pool dir): one new take
    # changed the golden, and no frame could be posed mid-record.
    "miclab": {
        "word": "moonlight",
        "state": {"mode": "record", "countdown": 3, "done": 5, "target": 8},
        "takes": [
            {"name": "light_006", "dur": 4.1, "gate": 0.99,
             "score": 0.91, "ok": True},
            {"name": "light_005", "dur": 4.1, "gate": 1.00,
             "score": 0.98, "ok": True},
            {"name": "light_003", "dur": 10.5, "gate": 1.00,
             "score": 1.00, "ok": True},
            {"name": "light_002", "dur": 8.2, "gate": 1.00,
             "score": 1.00, "ok": True},
            {"name": "light_001", "dur": 3.9, "gate": 0.48,
             "score": 0.31, "ok": False},
        ],
        "pool": 112,
        "ready": 112,
        "autotune": "autotuned 30%",
        "env": _kit_wave(),
    },
    # /perf — the engine's own performance payload (turn_count + the
    # rolling averages). The store publishes turn_count from here, so
    # without it the F1 TURNS tile renders "—" and the golden never
    # exercises the tile's number.
    "perf": _kit_perf(),
    # Kit F2 golden: one typed turn (you block + her block + latency
    # chips), then the card's humanised bus — speech/silence/wake/
    # command/sysmon + a 4× ConfigChanged flood that must fold to one
    # `config … · ×4` row. Standalone events keep it representative
    # until a second turn lands. Fingerprint dedupe keys on
    # (event, timestamp), so every stamp is unique.
    "events": {"events": _kit_events() + [
        # the kit's bus (demo_data.D.EVENTS) — the humanised event card
        # on F2 reads exactly like the reference
        {"event": "SpeechDetected", "timestamp": _T0 + 35,
         "data": {"confidence": 0.5967498}},
        {"event": "SilenceDetected", "timestamp": _T0 + 37,
         "data": {"duration": 2.0039, "semantic_complete": False}},
        {"event": "SpeechDetected", "timestamp": _T0 + 37,
         "data": {"confidence": 0.771}},
        {"event": "SilenceDetected", "timestamp": _T0 + 39,
         "data": {"duration": 2.0341, "semantic_complete": False}},
        {"event": "SysmonAlert", "timestamp": _T0 + 40,
         "data": {"text": "ram 95%", "key": "ram"}},
        # eight config events — the card folds repeats into one row
        # (`config … · ×8`), which is the kit's behaviour
        {"event": "ConfigChanged", "timestamp": _T0 + 44,
         "data": {"mic_muted": False}},
        {"event": "ConfigChanged", "timestamp": _T0 + 45,
         "data": {"mic_muted": False}},
        {"event": "ConfigChanged", "timestamp": _T0 + 46,
         "data": {"mic_muted": False}},
        {"event": "ConfigChanged", "timestamp": _T0 + 47,
         "data": {"mic_muted": False}},
        {"event": "ConfigChanged", "timestamp": _T0 + 48,
         "data": {"mic_muted": False}},
        {"event": "ConfigChanged", "timestamp": _T0 + 49,
         "data": {"mic_muted": False}},
        {"event": "ConfigChanged", "timestamp": _T0 + 50,
         "data": {"mic_muted": False}},
        {"event": "ConfigChanged", "timestamp": _T0 + 51,
         "data": {"mic_muted": False}},
        {"event": "WakeDetected", "timestamp": _T0 + 47,
         "data": {"persona": "zero_two", "confidence": 0.999}},
        {"event": "SpeechDetected", "timestamp": _T0 + 48,
         "data": {"confidence": 0.771}},
        {"event": "CommandReady", "timestamp": _T0 + 50,
         "data": {"duration": 18.24, "samples": 291840}},
        {"event": "ASRCompleted", "timestamp": _T0 + 50,
         "data": {"latency_ms": 54, "flush": True}},
]},
    "bus_recent": {"count": 12, "entries": [
        {"ts": "2026-09-24 01:22", "title": "Fixed: Falling Star vault",
         "desc": "five root causes on the homepage animation"},
        {"ts": "2026-09-20 18:05", "title": "TUI4 F6 doctor rebuild",
         "desc": "single source of truth for flap/recovered"},
        {"ts": "2026-09-20 12:40", "title": "Wake model retrain",
         "desc": "moonlight · 96 takes · 0.92 mean"},
        {"ts": "2026-09-19 22:10", "title": "VAD gate notes",
         "desc": "FireRed over the old NCNN path"},
        {"ts": "2026-09-19 09:31", "title": "TTS voice swap",
         "desc": "qiqi weights parked in VRAM"},
        {"ts": "2026-09-18 20:02", "title": "Persona zero_two",
         "desc": "hu_tao checkpoint loaded"},
        {"ts": "2026-09-18 08:15", "title": "Loop lag spike",
         "desc": "p99 649 ms · 5 stalls"},
        {"ts": "2026-09-17 19:44", "title": "Router patch",
         "desc": "cloud fallback off"},
        {"ts": "2026-09-17 11:05", "title": "Memory compaction",
         "desc": "2110 pages → 1826 after the prune"},
        {"ts": "2026-09-16 23:18", "title": "ASR service swap",
         "desc": "parakeet → service backend"},
        {"ts": "2026-09-16 14:27", "title": "Sketchy reply fixed",
         "desc": "no more phantom answers"},
        {"ts": "2026-09-15 21:03", "title": "First session",
         "desc": "her first morning"}]},
    "bus_search": ("→ Voice Loop Build 2026 08 09 (log) — "
                   "Wiki/Logs/voice-loop-build-2026-08-09.md\n"
                   "  → Moonlight Platform Architecture (concept) — "
                   "Wiki/Concepts/moonlight-platform-architecture.md"),
    # Only F7 reads ENGINE.timeline (verified by grep), so this payload is
    # the golden for turn-grouping + burst-collapse AND for the frame
    # itself: the kit's F7 poses the History card with FIVE turns (the
    # newest first) and an Activity curve behind them. Ours posed one
    # turn, so the card read as an empty transcript and its columns were
    # narrower than the reference's.
    "timeline": {"timeline": _kit_turns()},
    "whoami": {"persona": "moonlight"},
    "sysmon": {"cpu": 12, "ram": 40, "vram": 3.1},
    "heartbeat": {"beat": 1},
    # real /memory shape (verified :8760) — turns_per_persona actually
    # counts MESSAGES (voice_loop._SHARED_HISTORY), the key name lies.
    # WITHOUT this payload the F7 page's worker raised KeyError('memory')
    # and the page rendered EMPTY (every tile "—", no history, no
    # constellation) — and the golden was regenerated over that empty
    # frame, so the gate was green over a dead page.
    "memory": {"loaded": True,
               "turns_per_persona": {"moonlight": 52, "zero_two": 23},
               "total_msgs": 75, "log_entries": 2045},
    # F7 canned bus payloads — shapes verified against live :8771 so the
    # golden exercises the real code paths without reading the real vault.
    # bus_graph was dropped from this dict in the same edit that dropped
    # "memory": the constellation then had no nodes to draw.
    "bus_graph": {"nodes": _vault_nodes(),
                  "edges": [{"source": "Wiki/Logs/overview",
                             "target": "Wiki/Projects/overview"},
                            {"source": "Wiki/Concepts/overview",
                             "target": "Wiki/Memories/overview"}]},
}


def _seed_canned_store():
    # Mount-time reads need fixed values before the App is constructed.
    # Importing a helper must never seed other tests with a demo conversation.
    from copy import deepcopy
    for key in ("settings", "doctor", "miclab", "health", "stats", "perf",
                "sysmon", "timeline", "events", "whoami", "heartbeat",
                "memory", "bus_graph", "bus_recent"):
        STORE._set(key, deepcopy(_CANNED[key]), "test")


class _CannedEngine(engine_mod.EngineClient):
    """ENGINE stand-in: explicit overrides (a __getattr__ trick would
    never fire — the real methods exist on the base class). Canned
    payloads for known surfaces; EngineOffline for everything else,
    which drives the pages' documented degraded renders."""

    def health(self) -> dict:
        return dict(_CANNED["health"])

    def stats(self) -> dict:
        return dict(_CANNED["stats"])

    def providers(self) -> dict:
        return dict(_CANNED["providers"])

    def power_status(self) -> dict:
        return {
            "ok": True, "mode": "boost", "gpu": {"starlight_mib": 5050},
            "components": {key: {"enabled": True, "ready": True, "gpu_mib": mib}
                           for key, mib in (("stt", 1250), ("llm", 2800), ("tts", 1000))},
            "wake_lock": {"locked": False, "listener": "off"},
        }

    def change_power(self, *args, **kwargs):
        raise AssertionError("A screenshot must never apply a control")

    def capture_status(self):
        return self.stats()

    def caption_session(self, *a, **kw):
        raise engine_mod.EngineOffline("canned engine")

    def chat_result(self, *a, **kw):
        raise engine_mod.EngineOffline("canned engine")

    def mic(self) -> dict:
        return dict(_CANNED["mic"])

    def events(self) -> dict:
        return dict(_CANNED["events"])

    def memory(self) -> dict:
        return dict(_CANNED["memory"])

    def timeline(self) -> dict:
        return dict(_CANNED["timeline"])

    def perf(self) -> dict:
        # /perf carries the session's turn_count + the rolling averages
        # (the store publishes turn_count from here — without it the F1
        # TURNS tile renders "—"). The payload is canned, so the frozen
        # golden never touches the live engine — same contract as
        # vad_debug/skills/tools/agents/chat below.
        return dict(_CANNED["perf"])
    def vad_debug(self) -> dict:
        # dash's gate row calls this every poll — must degrade the same
        # way as live-offline ({} → 'unknown' backend) or the frozen
        # golden would hit the REAL engine over HTTP when it's running.
        raise engine_mod.EngineOffline("canned engine")

    def voice_diagnostics(self) -> dict:
        # Shared by F1/F4/F6. Without this override, STORE.refresh(force)
        # in _pre_freeze reaches the live engine and folds host timing and
        # incident alerts into golden frames.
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


def _patch_canned_engine(monkeypatch) -> None:
    """Patch every engine surface with the canned payloads.

    A plain helper (not a fixture) so other test modules can borrow the
    same engine without pytest's "fixtures are not meant to be called
    directly" guard.
    """
    _seed_canned_store()
    canned = _CannedEngine()
    # pages bind the name at import (`from ..engine import ENGINE`) —
    # patching engine_mod.ENGINE alone would leave every page live.
    # doctor's late inside-function import resolves via engine_mod.
    # Match the importing test's package, which pytest may resolve as
    # voice.tui4 even when engines.voice.tui4 is also imported.
    from . import app as _app, bus as _bus, power as _power, power_panel as _panel, store as _store
    from .pages import (chat as _chat, dash as _dash, memory as _memory,
                        miclab as _miclab, settings as _settings, workers as _workers)
    # L0: store.py binds ENGINE at import too — the single poller
    # reads it on every refresh, so it must be canned or the
    # goldens would hit the live engine (nondeterministic SVGs).
    for mod in (_app, _chat, _dash, _memory, _miclab, _settings,
                _workers, _store, _power, _panel, engine_mod):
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
    # Freeze only the F11 sample age. Textual still needs a running clock
    # for layout, input and worker delivery on slower CI machines.
    from types import SimpleNamespace
    monkeypatch.setattr(_panel, "time", SimpleNamespace(monotonic=lambda: 1.0))


@pytest.fixture(autouse=True)
def _canned_engine(monkeypatch):
    # Fixed epoch also needs a fixed local timezone to render the same clock
    # and conversation timestamps on CI and on the developer's workstation.
    with monkeypatch.context() as env:
        env.setenv("TZ", "Asia/Kolkata")
        env.delenv("NO_COLOR", raising=False)
        env.setattr(STORE, "_m", {})
        time.tzset()
        _patch_canned_engine(env)
        yield
    time.tzset()


def _freeze(app: StarlightApp) -> None:
    """Stop every repeating timer in the app AND all mounted widgets.

    MessagePump._timers is a WeakSet[Timer]; Timer.stop() is sync in 0.89.
    Without this the pages' own polls mutate text between runs.

    Also cancels in-flight workers: F5 `_reload` paints via
    call_from_thread, and a repaint landing after the freeze flips the
    frame between runs (the settings row values went offline ~50% of runs).
    """
    try:
        app.workers.cancel_all()
    except Exception:      # older textual / no worker manager
        pass
    for pump in [app, *app.walk_children()]:
        for timer in list(getattr(pump, "_timers", ())):
            timer.stop()
            pump._timers.discard(timer)


def _pre_freeze(pilot) -> None:
    """Seed the store, then one deterministic page _poll().

    L0: the app's single poller owns HTTP, but TUI4_FROZEN=1
    (this gate) returns from on_mount BEFORE it starts — so the
    store would stay empty and every page would render its
    offline branch. Seed it once from the canned engine (the
    store's ENGINE is monkeypatched to _CannedEngine too), then
    let the pages read the cached values exactly as they do
    live. The vad-gate row / chips / event feed / panels render
    only inside _poll(); the canned payloads + frozen clock keep
    the frame byte-stable.
    """
    with contextlib.suppress(Exception):  # seed must never break
        STORE.refresh(force=True)        # all endpoints, canned
        # F4's posed session (the take board, the countdown, the scope)
        STORE._set("miclab", dict(_CANNED["miclab"]), "test")
        # F5's pinned host readings (the wake thresholds, the TTS health…)
        STORE._set("settings", dict(_CANNED["settings"]), "test")
        # F6's memory-pressure trends (a curve, not a single point)
        STORE._set("doctor", dict(_CANNED["doctor"]), "test")
    with contextlib.suppress(Exception):  # poll must never break the frame
        pilot.app.query_one("#page-dash")._poll()
    # Deterministic topbar: TopBar paints once on mount — BEFORE this seed
    # and with no timers in frozen mode — so its flank chips used to encode
    # whatever STORE held at mount: empty for the FIRST test in a process
    # (degraded "✗ core · api —"), the previous test's leftover after that.
    # That made goldens test-ORDER dependent (pytest -k memory failed alone,
    # passed in the suite). Repaint from the seeded store with the same
    # anim state the mount paint used (offset 0 → 1, spark rest).
    with contextlib.suppress(Exception):
        # The persona persists to /tmp/starlight_persona — a gate that
        # toggles it (Tab-Tab, ctrl+alt+p) would otherwise repaint every
        # golden in the other persona's colour. Pin the canned persona.
        from .persona import PERSONA, PERSONAS
        PERSONA.current = PERSONAS["zero_two"]
        PERSONA._fade_from = None
    with contextlib.suppress(Exception):
        from . import theme as _theme
        from .app import TopBar
        _theme.ASTRA_OFFSET = 0
        bar = pilot.app.query_one(TopBar)
        bar._spark_i = 0
        bar.render_from(pilot.app)
    # Item-1/kit F2: chat renders only inside _poll(), and run_before runs
    # BEFORE the f2 press — so flip the page visible for two manual polls,
    # then restore. Poll 1 writes the transcript blocks + card rows; the
    # gate goes True and the partial advances between polls, so the
    # caption golden carries both tones (committed plain + provisional
    # italic + cyan caret). _set is store-private on purpose: the harness
    # owns the store in frozen mode. Timers stay stopped (_freeze below).
    with contextlib.suppress(Exception):
        chat = pilot.app.query_one("#page-chat")
        st = dict(_CANNED["stats"])
        STORE._set("vad_debug", {"vad_gate": {"is_speech": True}}, "test")
        st["live_asr"] = dict(st["live_asr"], last_partial="hey, are you")
        STORE._set("stats", st, "test")
        chat.display = True
        chat._poll()
        st["live_asr"]["last_partial"] = "hey, are you awake"
        STORE._set("stats", st, "test")
        chat._poll()
        chat.display = False
        # The header and dashboard read the same final speech sample.
        bar.render_from(pilot.app)
        pilot.app.query_one("#page-dash")._poll()
    # A theme repaint or resize must not erase the F8 sample. Exercise the
    # monitor's ordinary paint path without acquiring any real caption lease.
    import math
    import random
    page = pilot.app.query_one("#page-stt")
    s = page._monitor
    page._backend = "service · voice loop"
    page._captions._state = "active"
    s.connected = s.utt_open = True
    s.committed = "Show me the last build log"
    s.provisional = " and summarize the warnings"
    s.partial = s.committed + s.provisional
    s.lat.append(154)
    rng = random.Random(9)
    for i in range(120):
        envelope = max(0., math.sin(i / 120 * math.pi * 3.2)) ** 1.5
        s.ring.append(envelope * (.55 + .45 * rng.random()) * (1 if i % 2 else -1))
    s.finals.extend([("Check the microphone level.", 44, "22:23:12"),
                     ("Is the local model running?", 41, "22:23:53")])
    s.n_finals = len(s.finals)
    page._paint()
    _freeze(pilot.app)


@pytest.mark.parametrize("name,key", PAGES, ids=[n for n, _ in PAGES])
def test_page_golden(snap_compare, name: str, key: str) -> None:
    app = StarlightApp(no_login=True)
    assert snap_compare(
        app,
        press=[key],
        terminal_size=(120, 40),
        run_before=lambda pilot: _pre_freeze(pilot),
    )


async def _pre_compact(pilot):
    """A muted desktop with no turns, no legacy detection and a live coordinator."""
    _pre_freeze(pilot)
    stats = dict(_CANNED["stats"], mic_muted=True, mic_user_muted=True,
                 listen_all=True, live_asr={}, stt_session={}, vad={}, wake={},
                 verifier={"enabled": False}, capture={"running": True, "rms": 0.},
                 power={"mode": "boost", "components": {"stt": True, "llm": True, "tts": True}},
                 gpu=dict(_CANNED["stats"]["gpu"], vram_used_gb=5.0,
                          parts=[["asr", 1250], ["llm", 2800], ["tts", 1000]]))
    for key, value in (("stats", stats), ("vad_debug", {}), ("timeline", {"timeline": []}),
                       ("events", {"events": []}), ("turn_count", 0), ("core_up", True),
                       ("persona", "zero_two"), ("vram_used_gb", 5.0)):
        STORE._set(key, value, "test")
    pilot.app._mic_muted = pilot.app._mic_user_mode = True
    pilot.app._refresh_context()
    # The activity summary uses its measured row count. Let the compact
    # layout settle before asking it to render the second line.
    await pilot.pause()
    pilot.app.query_one("#page-dash")._poll()
    pilot.app._tick()


async def _pre_power(pilot):
    await _pre_compact(pilot)
    await pilot.press("f11")
    await pilot.pause(.15)
    # Snapshot the selected mode after the press, never the transient
    # 200 ms mouse-down tint, which can outlive the frozen timers.
    pilot.app.screen.query_one("#mode-balanced").active_effect_duration = 0
    await pilot.click("#mode-balanced")
    await pilot.pause(.15)
    assert not pilot.app.screen.query_one("#power-apply").disabled
    _freeze(pilot.app)


def test_compact_golden(snap_compare) -> None:
    assert snap_compare(StarlightApp(no_login=True), terminal_size=(80, 24),
                        run_before=_pre_compact)


def test_power_golden(snap_compare) -> None:
    assert snap_compare(StarlightApp(no_login=True), terminal_size=(104, 32),
                        run_before=_pre_power)


def test_history_golden(snap_compare) -> None:
    """The kit's r3-04 history view inside F7 (press f7, then h).

    Its data is the frozen kit pose from history_data.demo_sessions, so
    the golden never reads the real conversation log or turn trace.
    """
    app = StarlightApp(no_login=True)
    assert snap_compare(
        app,
        press=["f7", "h"],
        terminal_size=(120, 40),
        run_before=lambda pilot: _pre_freeze(pilot),
    )


def _blush_filler(n: int) -> list[tuple[str, str, str]]:
    return [("00:00", "you", "…"), ("00:00", "her", "…")] * n


_BLUSH_SEARCH = [
    {"day_short": "today", "span": "08:31–08:56",
     "rows": _blush_filler(9) + [
         ("08:41", "her", "Say it once more and I'll start blushing."),
     ]},
    {"day_short": "today", "span": "00:12–01:40",
     "rows": _blush_filler(21) + [
         ("00:47", "you", "lol are you blushing"),
         ("00:47", "her",
          "Blushing? Me? It's the GPU fan, darling. It runs hot."),
     ]},
    {"day_short": "sun", "span": "22:18–23:05",
     "rows": _blush_filler(6) + [
         ("22:30", "her",
          "Stop that, I'm blushing — and I don't even have cheeks."),
     ]},
    {"day_short": "sat", "span": "20:55–21:30",
     "rows": _blush_filler(2) + [
         ("21:04", "you", "make her blush less, it's every other reply"),
         ("21:05", "her",
          "Noted. Blushing reduced by forty percent. Allegedly."),
     ]},
]


def test_search_golden(snap_compare) -> None:
    """The kit's r3-05 search frame over six 'blush' rows at 120×40."""
    app = StarlightApp(no_login=True)

    async def before(pilot) -> None:
        _pre_freeze(pilot)
        await pilot.press("f7")
        await pilot.pause()
        await pilot.press("h")
        await pilot.pause()
        pilot.app.push_screen(
            HistorySearchScreen(_BLUSH_SEARCH, lambda *_: None))
        await pilot.pause()
        pilot.app.screen.query_one("#search-input", Input).value = "blush"
        await pilot.pause()

    assert snap_compare(app, terminal_size=(120, 40), run_before=before)

