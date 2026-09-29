"""F5 Settings — the live config registry, ported from v1 (voice_tui.py).

`actions()` is the single source of truth: the same (section, label, value,
kind, key) rows drive BOTH this screen and the Ctrl+P palette. Every value is
real (engine /config, systemd states, /tmp mode file); every action maps 1:1
to v1's do_palette_action handlers.
"""
# Textual 8.2.8's stubs type Widget.parent as a bare DOMNode and App without
# this app's own methods, and vram_budget is a runtime sibling import (the
# TUI's cwd IS engines/voice), so Pyright reports ~45 framework-typing
# artifacts here — content_region / flash / action_page / vram_budget. They
# are verified by the runtime gates (smoke 67 + pty 8 + snapshots) instead.
# pyright: reportAttributeAccessIssue=false, reportOptionalMemberAccess=false, reportMissingImports=false
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import threading
import time
import urllib.request

from textual import work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets import Input, Static

from .. import cadence, theme
from ..engine import ENGINE
from ..theme import offline_line

# P15 snapshot gate: goldens must not read live HTTP//tmp — actions()
# would otherwise bake whatever the host is running and drift on every
# config change (this is what broke the settings golden). Frozen mode
# reads canned defaults instead; smoke/polish (live engine) unaffected.
_FROZEN = os.environ.get("TUI4_FROZEN") == "1"

# Canned /config payload for frozen mode — the all-on defaults the
# goldens bake (keeps them stable while matching the live shape).
_FROZEN_CONFIG = {"/config": {
    "wake": {"threshold": {"moonlight": 0.30, "zero_two": 0.30}},
    "vad": {"semantic_enabled": True, "silence_threshold": 0.9},
    "barge_in": {"rms_threshold": 0.06},
    "backchannel": {"enabled": True},
    "aec": {"enabled": True},
    "voice_loop": True, "llm_stream": True, "predict": True,
    "clap": {"enabled": True}, "heartbeat": {"enabled": True},
    "verify": {"enabled": False}, "fast_reply": True,
}}


def _cadence_ms() -> int:
    return cadence.MS

# DEFENSIVE PARSERS (F4 miclab precedent, 2026-09-28): every value below
# crosses HTTP from the engine / ASR / TTS, so a stray str/None/NaN must
# not raise inside actions() — a throw there killed the whole page behind
# a misleading "engine offline" chip (the reload worker catches everything).
def _f(x, d: float = 0.0) -> float:
    """Float a registry/HTTP value, tolerating junk, NaN and the "0.9s" unit."""
    try:
        v = float(str(x).strip().rstrip("s") if isinstance(x, str) else x)
    except (TypeError, ValueError):
        return d
    return v if v == v else d  # NaN → default


def _i(x, lo: int, hi: int) -> int:
    """Clamped int for the budget/counter math (same cross-HTTP contract)."""
    try:
        return max(lo, min(hi, int(x)))
    except (TypeError, ValueError, OverflowError):
        return lo

REFRESH_MS = [250, 500, 1000, 2000]
PRESETS = {"high": ("normal", 0.30, 0.15),
           "normal": ("strict", 0.40, 0.20),
           "strict": ("high", 0.22, 0.10)}


def _get(path: str):
    if _FROZEN:
        return _FROZEN_CONFIG.get(path)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:8760{path}", timeout=3) as r:
            return json.loads(r.read())
    except Exception:
        return None


def _post(path: str, payload: dict) -> bool:
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:8760{path}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5)
        return True
    except Exception:
        return False


def _vs() -> dict:
    """Moonlight voice enable-state from :9880 ({} on offline)."""
    if _FROZEN:
        return {"qiqi": True, "zero_two": True}
    try:
        with urllib.request.urlopen("http://127.0.0.1:9880/voice-state", timeout=2) as x:
            return json.loads(x.read()).get("enabled") or {}
    except Exception:
        return {}


def _voice_post(path: str, who: str) -> bool:
    return bool(_tts(path, {"voice": who}))


def _voice_count_loaded() -> int:
    """Resident (GPU-loaded) voice count from :9880 /health — 0 when offline.
    Distinct from _vs(): 'enabled' is intent, 'voices_loaded' is VRAM cost."""
    if _FROZEN:
        return 0
    try:
        with urllib.request.urlopen("http://127.0.0.1:9880/health", timeout=2) as x:
            return len(json.loads(x.read()).get("voices_loaded") or [])
    except Exception:
        return 0


# 2nd-voice confirmation token (user 2026-09-23 policy): enabling voice #2
# while one is resident costs ~2.9G VRAM → KV ctx drops to the floor.
CONFIRM_2VOICE = "⚠ confirm"
# Force flag for the confirming Enter (set by SettingsPage._do_action,
# consumed once by run()). Module-level dict: no app attribute to type.
_FORCED: dict[str, str] = {"key": ""}  # "" = nothing armed


def _voice_toggle(who: str, on: bool, force: bool = False) -> str:
    """Enable/disable one GPT-SoVITS voice with the single-voice VRAM guard.
    Without force, enabling a 2nd resident voice returns CONFIRM_2VOICE."""
    if on and not force:
        try:
            kv = (ENGINE.stats() or {}).get("kv") or {}
            resident = int(kv.get("voices") or 0) or _voice_count_loaded()
        except Exception:
            resident = _voice_count_loaded()
        if resident >= 1:
            ctx = ((ENGINE.stats() or {}).get("kv") or {}).get("ctx_target")
            return f"{CONFIRM_2VOICE}|{ctx or 8192}"
    ok = _voice_post("/voice/enable" if on else "/voice/disable", who)
    return f"{who} {'on' if on else 'off'} ✓" if ok else "✗ tts offline"


def _tts(path: str, payload: dict, timeout: float = 5.0):
    """Moonlight TTS server :9880 POST → parsed JSON (None on offline)."""
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:9880{path}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except Exception:
        return None


def _tts_config() -> dict:
    """{streaming_mode, is_half, auto_emotion, voices_loaded} ({} offline)."""
    if _FROZEN:
        return {"streaming_mode": True, "is_half": True,
                "auto_emotion": True, "voices_loaded": ["qiqi", "zero_two"]}
    try:
        with urllib.request.urlopen("http://127.0.0.1:9880/config",
                                    timeout=2) as x:
            return json.loads(x.read())
    except Exception:
        return {}


def _asr_config() -> dict:
    """ASR admin :8766 /config GET → {streaming: bool} ({} on offline)."""
    if _FROZEN:
        return {"streaming": True}
    try:
        with urllib.request.urlopen("http://127.0.0.1:8766/config",
                                    timeout=2) as x:
            return json.loads(x.read())
    except Exception:
        return {}


def _svc_state(unit: str) -> str:
    """Full is-active state (active/activating/inactive/failed...)."""
    if _FROZEN:
        return "active"
    try:
        return subprocess.run(
            ["systemctl", "--user", "is-active", unit],
            capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        return "unknown"


def _svc(unit: str) -> bool:
    return _svc_state(unit) == "active"


def _mode() -> str:
    if _FROZEN:
        return "both"
    try:
        return open("/tmp/starlight_voice_mode").read().strip() or "both"
    except OSError:
        return "both"


def _dev(gpu_unit: str, cpu_unit: str) -> str:
    """Device switch value: which of the mutually-exclusive units is up.

    'activating' counts as its target state — mid-swap the row shows
    where the switch is GOING, not a misleading 'off'.
    """
    gpu, cpu = _svc_state(gpu_unit), _svc_state(cpu_unit)
    if gpu in ("active", "activating"):
        return "gpu"
    if cpu in ("active", "activating"):
        return "cpu"
    return "off"


_CACHE: tuple[float, list] | None = None
CACHE_TTL = 2.0  # s — palette per-keystroke reads cached registry
_LIVE: dict = {}  # action key → live /stats readout (refreshed with _CACHE)


def _vram_str(s: dict) -> str | None:
    """VRAM budget line: used/total · LLM base+KV · ASR · resident voices.
    All from /stats (gpu + kv blocks) + vram_budget constants — zero extra
    HTTP. Shows the governor's live math the user asked to see."""
    if not s:
        return None
    try:
        # engines/voice is the TUI's cwd (moonvoice), so this runtime
        # sibling import only resolves when launched from there
        import vram_budget as vb
    except Exception:
        return None
    g = s.get("gpu") or {}
    kv = s.get("kv") or {}
    vu, vt = g.get("vram_used_gb"), g.get("vram_total_gb")
    if vu is None:
        return None
    voices = _i(kv.get("voices") or 0, 0, 8)
    b = vb.budget(voices)   # the governor's own math — show truth, not a copy
    over = b['kv_mb'] < 0 or vu * 1024 > b['policy_mb']
    col = theme.FAILED if over else theme.HEALTHY
    seg = (f"[{col}]{vu:.1f}/{vt:.1f}G[/] · line {b['policy_mb']}M · "
           f"llm {b['llm_base_mb']}M + tts {b['tts_mb']}M + "
           f"asr {b['asr_mb']}M → kv {b['kv_mb']}M "
           f"= ctx {_i(b['ctx_tokens'], 0, 10**7) // 1024}k · voices {voices}")
    return seg


def _live_vals(s: dict) -> dict:
    """Per-row LIVE readouts from one /stats payload ('—' when absent).

    The value column shows what /config says; this shows what the
    engine is DOING right now (wake score, VAD state, effective
    barge-in guard, live thresholds as the engine actually loaded
    them). Empty stats (engine offline) → every readout '—'.
    """
    def port(n: str) -> str | None:
        ports = s.get("ports")
        if not ports:          # engine offline / stats degraded → '—'
            return None
        return "up" if ports.get(n) else "down"

    def f2(x) -> str | None:
        try:
            return f"{float(x):.2f}"
        except (TypeError, ValueError):
            return None

    def d(x) -> dict:  # canned/live payloads mix dicts and scalars —
        return x if isinstance(x, dict) else {}

    w, vad, bi = d(s.get("wake")), d(s.get("vad")), d(s.get("barge_in"))
    ver, la = d(s.get("verifier")), d(s.get("live_asr"))
    sem, aec, cap = d(s.get("semantic_vad")), d(s.get("aec")), d(s.get("capture"))
    thr = d(w.get("threshold"))
    scores = d(w.get("last_scores"))
    v = {
        # :9880 = Moonlight TTS (voices + its config), :9881 pocket,
        # :8081 local LLM, :8765 = ASR admin probe (KNOWN_PORTS map).
        "voice_qiqi": port("9880"), "voice_zero_two": port("9880"),
        "voice_mi": port("9880"),
        "vram": _vram_str(s),
        "emotion": port("9880"), "tts_half": port("9880"),
        "tts_stream": port("9880"), "tts_voices": port("9880"),
        "pocket": port("9881"), "llm_device": port("8081"),
        "asr_device": port("8765"),
        "llm_mode": s.get("llm_mode"),          # live mode vs /tmp file
        "wake": f2(max(scores.values())) if scores else None,
        "wake_sens": f2(thr.get("moonlight")),  # engine-loaded threshold
        "wake_moon": f2(thr.get("moonlight")),
        "wake_zt": f2(thr.get("zero_two")),
        "vad_on": ("speak" if vad.get("is_speaking") else "idle") if vad else None,
        "vad_sil": (f"{_f(vad.get('silence_duration'), 0.0):.1f}s"
                    if vad.get("silence_duration") is not None else None),
        "semantic": ("live" if sem.get("transcript") else "quiet") if sem else None,
        "bi_rms": f2(bi.get("effective_threshold")),  # adaptive guard now
        "verify_on": f2(ver.get("last_score")),
        "asr_stream": ("live" if la.get("active") else "idle") if la else None,
        "voice_loop": ("loop" if s.get("post_wake") else "idle") if s else None,
        "aec": ("on" if aec.get("enabled") else "off") if aec else None,
        "mic": f2(cap.get("rms")),              # live mic level
        # FireRed wake-gate backend (live literal from vad_telemetry) —
        # read-only row: the engine picks the backend at boot, not here.
        "vad_gate_backend": (d(s.get("vad_telemetry")).get("backend")
                             or None),
        # live pocket/sovits routing — normalized to the row's vocabulary
        # (engine stores the literal "gpt-sovits"; row shows "sovits")
        "tts_engine": ("pocket"
                       if s.get("tts_engine") == "pocket" else "sovits")
        if s.get("tts_engine") else None,
    }
    return {k: (x if x else "—") for k, x in v.items()}


_THEME_NOW = "starlight"  # kept current by SettingsPage._sync_theme()


def _ui_theme(cur: str | None = None) -> str:
    """UI theme name for the registry row (`cur` records a change)."""
    if cur:
        global _THEME_NOW
        _THEME_NOW = cur
    return _THEME_NOW


def actions(force: bool = False) -> list[tuple[str, str, str, str, str]]:
    """(section, label, current value, kind, action key) — values are REAL."""
    global _CACHE
    import time as _t
    if not force and _CACHE and _t.time() - _CACHE[0] < CACHE_TTL:
        return _CACHE[1]
    cfg = _get("/config") or {}
    wake = (cfg.get("wake") or {})
    thr = (wake.get("threshold") or {})
    wm = _f(thr.get("moonlight", 0.3), 0.3)
    wz = _f(thr.get("zero_two", 0.3), 0.3)
    vad = (cfg.get("vad") or {})
    bi = (cfg.get("barge_in") or {})
    try:
        stats = ENGINE.stats() or {}
    except Exception:
        stats = {}
    live = _live_vals(stats)   # {} / offline stats → all-'—' readouts
    # WAKE SWITCH v2 (2026-09-21): the switch reads the ENGINE's live
    # listen_all flag (POSTed to /stats echo), not a threshold heuristic.
    listen_all = bool(cfg.get("listen_all", False))
    mic_lbl = (stats.get("capture") or {}).get("device_label", "analog")
    vs = _vs()
    tc = _tts_config()
    # TTS ENGINE ROW (2026-09-21): read tts_engine from the ENGINE's /config
    # (:8760 — the live _vl.TTS_ENGINE mirror), NOT from _tts_config() (:9880).
    # The :9880 server has no tts_engine field, so the old tc.get() was always
    # undefined → row rendered "sovits" forever and run() re-posted "pocket"
    # every time = the user-reported dead one-way switch.
    eng_row = "pocket" if cfg.get("tts_engine") == "pocket" else "sovits"
    rows = [
        ("VOICE", "VRAM budget", "—", "live", "vram"),
        ("VOICE", "Speak · qiqi", "on" if vs.get("qiqi", True) else "off",
         "toggle", "voice_qiqi"),
        ("VOICE", "Speak · zero_two", "on" if vs.get("zero_two", True) else "off",
         "toggle", "voice_zero_two"),
        ("VOICE", "Speak · mi", "on" if vs.get("mi", True) else "off",
         "toggle", "voice_mi"),
        ("VOICE", "Auto emotion",
         "on" if tc.get("auto_emotion", True) else "off", "toggle", "emotion"),
        ("VOICE", "TTS fp16",
         "on" if tc.get("is_half", True) else "off", "toggle", "tts_half"),
        ("VOICE", "TTS streaming",
         "on" if tc.get("streaming_mode", True) else "off", "toggle",
         "tts_stream"),
        # WAKE SWITCH v2 (2026-09-21, regenerated row per user spec):
        # ON = wake-gated (only wake words respond, rest ignored);
        # OFF = listen-all (every word answered in realtime). Replaces the
        # old "wake_enabled" toggle whose OFF state just deafened her.
        ("VOICE", "Wake switch (gated ↔ listen-all)",
         "listen-all" if listen_all else "gated", "toggle", "wake"),
        ("VOICE", "Wake sensitivity",
         "high" if wm <= 0.22 else ("normal" if wm <= 0.3 else "off"),
         "cycle", "wake_sens"),
        ("VOICE", "Wake thr · moonlight", f"{wm:.2f}", "cycle", "wake_moon"),
        ("VOICE", "Wake thr · zero_two", f"{wz:.2f}", "cycle", "wake_zt"),
        ("VOICE", "Semantic VAD",
         "on" if vad.get("semantic_enabled", True) else "off", "toggle",
         "semantic"),
        ("VOICE", "VAD silence",
         f"{_f(vad.get('silence_threshold', 0.9), 0.9):.1f}s", "cycle",
         "vad_sil"),
        ("VOICE", "Barge-in RMS",
         f"{_f(bi.get('rms_threshold', 0.06), 0.06):.2f}", "cycle", "bi_rms"),
        ("VOICE", "Backchannels",
         "on" if (cfg.get("backchannel") or {}).get("enabled", True) else "off",
         "toggle", "backchannel"),
        ("VOICE", "AEC",
         "on" if (cfg.get("aec") or {}).get("enabled", True) else "off",
         "toggle", "aec"),
        # F5 switches (2026-09-11)
        ("VOICE", "Assistant (voice loop)",
         "on" if cfg.get("voice_loop", True) else "off", "toggle", "voice_loop"),
        ("VOICE", "VAD (speech detect)",
         "on" if vad.get("enabled", True) else "off", "toggle", "vad_on"),
        # read-only live readout — run() no-ops on it (backend is
        # engine-boot-selected; see _live_vals vad_gate_backend)
        ("VOICE", "VAD backend", str(live.get("vad_gate_backend", "—")),
         "live", "vad_gate_backend"),
        ("VOICE", "LLM token streaming",
         "on" if cfg.get("llm_stream", True) else "off", "toggle", "llm_stream"),
        # F5 switches (2026-09-13): local-LLM chain-of-thought + realtime
        # streaming TTS + instant regex replies.
        ("VOICE", "LLM reasoning (thinking)",
         "on" if cfg.get("llm_reasoning", False) else "off", "toggle",
         "llm_reasoning"),
        ("VOICE", "TTS engine · personas",
         eng_row, "cycle",
         "tts_engine"),
        # MODEL SWITCH (2026-09-21): omni = cloud :20128, local = MiniCPM
        # :8081 (VRAM), both = local-first with cloud fallback. cycles via
        # POST :8760/config {"llm_mode": ...} (route added 2026-09-21);
        # live value comes from /stats llm_mode.
        ("VOICE", "LLM model (omni/local/both)",
         str(live.get("llm_mode", "omni")), "cycle", "llm_mode"),
        ("VOICE", "TTS streaming (engine :8760)",
         "on" if cfg.get("tts_stream", True) else "off", "toggle",
         "tts_streaming"),
        ("VOICE", "Chat audio replies",
         "on" if cfg.get("chat_speak", True) else "off", "toggle", "chat_speak"),
        ("VOICE", "Predictions (proactive)",
         "on" if cfg.get("predict", True) else "off", "toggle", "predict"),
        ("VOICE", "Clap activation",
         "on" if (cfg.get("clap") or {}).get("enabled", True) else "off",
         "toggle", "clap"),
        ("VOICE", "Heartbeat (idle check-in)",
         "on" if (cfg.get("heartbeat") or {}).get("enabled", True) else "off",
         "toggle", "heartbeat"),
        ("VOICE", "Speaker verification",
         "on" if (cfg.get("verify") or {}).get("enabled", False) else "off",
         "toggle", "verify_on"),
        ("VOICE", "Fast replies (no LLM)",
         "on" if cfg.get("fast_reply", True) else "off",
         "toggle", "fast_reply"),
        # DUPLICATE ROW FIX (2026-09-21, audit item 1): this row used to
        # display the stale /tmp/starlight_voice_mode file while posting to
        # the engine — two rows, one setting, guaranteed disagreement. The
        # VOICE "LLM model" row (same action key) is the single source of
        # truth now; PIPELINE keeps the mode TOGGLE (local-only ↔ both).
        ("PIPELINE", "Local-LLM only (fallback omni)",
         "on" if _mode() == "local" else "off", "toggle", "llm_local_only"),
        ("PIPELINE", "ASR device",
         _dev("parakeet-asr", "parakeet-cpu"), "cycle", "asr_device"),
        ("PIPELINE", "ASR streaming partials",
         "on" if _asr_config().get("streaming", True) else "off",
         "toggle", "asr_stream"),
        ("PIPELINE", "LLM device",
         _dev("starlight-llm", "starlight-llm-cpu"), "cycle",
         "llm_device"),
        ("PIPELINE", "TTS voices (GPU)",
         "on" if _svc("moonlight-tts") else "off", "toggle", "tts_voices"),
        ("PIPELINE", "Pocket workers (CPU)",
         "on" if _svc("pocket-tts") else "off", "toggle", "pocket"),
        ("PIPELINE", "Mic input", mic_lbl, "cycle", "mic"),
        ("TEST", "Fire wake · moonlight", "→", "action", "test_moon"),
        ("TEST", "Fire wake · zero_two", "→", "action", "test_zt"),
        ("TEST", "Speak test (qiqi)", "→", "action", "speak_test"),
        ("TEST", "Speak sad · qiqi", "→", "action", "speak_sad"),
        ("TEST", "Hush TTS (barge)", "→", "action", "tts_hush"),
        ("TEST", "Preload voices VRAM", "→", "action", "tts_preload"),
        ("TEST", "Replay last wake (replay)", "→", "action", "wake_replay"),
        ("UI", "Refresh interval", f"{_cadence_ms()}ms", "cycle", "refresh"),
        ("UI", "UI theme", _ui_theme(), "cycle", "ui_theme"),
    ]
    _CACHE = (_t.time(), rows)
    _LIVE.clear()
    _LIVE.update(live)
    return rows


def run(key: str, app=None) -> str:
    """Execute a registry action → ack line (v1 do_palette_action parity).

    `app` optional: only the refresh action needs it (cadence reschedule).
    """
    items = {k: (val, kind)
             for _sec, _lbl, val, kind, k in actions(force=True)}
    item = items.get(key)
    if not item:
        return f"✗ unknown action {key}"
    val, kind = item
    if kind == "live":  # read-only telemetry row — nothing to run
        return f"{key}: {val} (read-only)"

    def cyc(cur, lo, hi, step):
        v = _f(cur, lo) + step
        return round(lo, 2) if v > hi else round(v, 2)

    if key in ("voice_qiqi", "voice_zero_two", "voice_mi"):
        who = {"voice_qiqi": "qiqi", "voice_mi": "mi",
               "voice_zero_two": "zero_two"}[key]
        on = val != "on"
        force = _FORCED["key"] == key
        _FORCED["key"] = ""
        return _voice_toggle(who, on, force=force)
    if key == "emotion":
        on = val != "on"
        r = _tts("/config", {"auto_emotion": on})
        if r is None:
            return "✗ tts offline"
        return f"auto emotion {'on' if on else 'off'} ✓"
    if key in ("tts_half", "tts_stream"):
        on = val != "on"
        field = "is_half" if key == "tts_half" else "streaming_mode"
        r = _tts("/config", {field: on})
        if r is None:
            return "✗ tts offline"
        note = " (next synth hot-reloads config)" if key == "tts_half" else ""
        return f"{field} {'on' if on else 'off'} ✓{note}"
    if key == "wake":
        # WAKE SWITCH v2 (2026-09-21): val is the current MODE string —
        # "gated" or "listen-all". Toggle flips the semantics, not the
        # wake threshold. Post the NEXT state (this is exactly the class
        # of bug the old tts_engine ternary had — post the NEXT value).
        going_listen_all = val != "listen-all"
        return (f"wake switch → {'listen-all' if going_listen_all else 'gated'} ✓"
                if _post("/config", {"listen_all": going_listen_all})
                else "✗ engine offline")
    if key in ("wake_moon", "wake_zt"):
        who = "moonlight" if key == "wake_moon" else "zero_two"
        v = (cyc(val, 0.10, 0.90, 0.05) if kind == "cycle"
             else round(_f(val, 0.30), 2))
        return f"{who} thr {v:.2f} ✓" if _post(
            "/config", {"wake": {"threshold": {who: v}}}) else "✗ engine offline"
    if key == "wake_sens":
        nxt, m, z = PRESETS.get(val, ("high", 0.22, 0.10))
        return (f"wake sensitivity → {nxt} (m {m}/zt {z}) ✓" if _post(
            "/config", {"wake": {"threshold": {"moonlight": m,
                                               "zero_two": z}}})
                else "✗ engine offline")
    if key == "semantic":
        on = val != "on"
        return f"semantic vad {'on' if on else 'off'} ✓" if _post(
            "/config", {"vad": {"semantic_enabled": on}}) else "✗ engine offline"
    if key == "vad_sil":
        v = cyc(val.rstrip("s"), 0.3, 3.0, 0.1)
        return f"vad silence {v:.1f}s ✓" if _post(
            "/config", {"vad": {"silence_threshold": v}}) else "✗ engine offline"
    if key == "bi_rms":
        v = cyc(val, 0.02, 0.20, 0.01)
        return f"barge-in rms {v:.2f} ✓" if _post(
            "/config", {"barge_in": {"rms_threshold": v}}) else "✗ offline"
    if key == "backchannel":
        on = val != "on"
        return f"backchannels {'on' if on else 'off'} ✓" if _post(
            "/config", {"backchannel": {"enabled": on}}) else "✗ offline"
    if key == "aec":
        on = val != "on"
        return f"aec {'on' if on else 'off'} ✓" if _post(
            "/config", {"aec": {"enabled": on}}) else "✗ engine offline"
    # F5 switches (2026-09-11)
    if key == "voice_loop":
        on = val != "on"
        return f"assistant {'on' if on else 'off'} ✓" if _post(
            "/config", {"voice_loop": on}) else "✗ engine offline"
    if key == "vad_on":
        on = val != "on"
        return f"VAD {'on' if on else 'off'} ✓" if _post(
            "/config", {"vad": {"enabled": on}}) else "✗ engine offline"
    if key == "llm_stream":
        on = val != "on"
        return f"streaming {'on' if on else 'off'} ✓" if _post(
            "/config", {"llm_stream": on}) else "✗ engine offline"
    if key == "chat_speak":
        on = val != "on"
        return f"chat audio {'on' if on else 'off'} ✓" if _post(
            "/config", {"chat_speak": on}) else "✗ engine offline"
    if key == "predict":
        on = val != "on"
        return f"predictions {'on' if on else 'off'} ✓" if _post(
            "/config", {"predict": on}) else "✗ engine offline"
    if key == "llm_reasoning":
        on = val != "on"
        return f"thinking {'on' if on else 'off'} ✓" if _post(
            "/config", {"llm_reasoning": on}) else "✗ engine offline"
    if key == "tts_engine":
        # row value: "pocket" = on pocket, "sovits" = on gpt-sovits —
        # cycle to the OTHER engine (2026-09-21: was inverted, re-posted
        # the current engine = silent no-op, user-reported dead switch)
        nxt = "pocket" if val == "sovits" else "gpt-sovits"
        return f"voice engine → {nxt} ✓" if _post(
            "/config", {"tts_engine": nxt}) else "✗ engine offline"
    if key == "llm_mode":
        # MODEL SWITCH cycle: omni → local → both → omni. Validated by the
        # engine route (unknown values ignored); live /stats readout
        # confirms on the next refresh tick.
        order = ["omni", "local", "both"]
        cur = str(val) if val in order else "omni"
        nxt = order[(order.index(cur) + 1) % 3]
        return f"llm mode → {nxt} ✓" if _post(
            "/config", {"llm_mode": nxt}) else "✗ engine offline"
    if key == "tts_streaming":
        # row value + this toggle both read/write the ENGINE's tts_stream
        # (:8760/config) — was a read(:9880 streaming_mode)/write(:8760
        # tts_stream) mismatch, the same disease as the dead engine switch
        on = val != "on"
        return f"tts streaming {'on' if on else 'off'} ✓" if _post(
            "/config", {"tts_stream": on}) else "✗ engine offline"
    if key == "llm_local_only":
        # DUPLICATE ROW FIX: single PIPELINE toggle for local-only vs both;
        # full omni/local/both selection stays on the VOICE LLM-model row
        nxt = "local" if val != "local" else "both"
        return f"llm local-only {'on' if nxt == 'local' else 'off'} ✓" if _post(
            "/config", {"llm_mode": nxt}) else "✗ engine offline"
    if key == "clap":
        on = val != "on"
        return f"clap {'on' if on else 'off'} ✓" if _post(
            "/config", {"clap": {"enabled": on}}) else "✗ engine offline"
    if key == "heartbeat":
        on = val != "on"
        return f"heartbeat {'on' if on else 'off'} ✓" if _post(
            "/config", {"heartbeat": {"enabled": on}}) else "✗ engine offline"
    if key == "verify_on":
        on = val != "on"
        r = _post("/config", {"verify": {"enabled": on}})
        return f"verify {'on' if on else 'off'} ✓" if r else "✗ engine offline"
    if key == "fast_reply":
        on = val != "on"
        return f"fast replies {'on' if on else 'off'} ✓" if _post(
            "/config", {"fast_reply": on}) else "✗ engine offline"
    if key == "asr_stream":
        on = val != "on"
        try:
            req = urllib.request.Request(
                "http://127.0.0.1:8766/config",
                data=json.dumps({"streaming": on}).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=3) as r:
                json.loads(r.read() or b"{}")
            return f"ASR streaming {'on' if on else 'off'} ✓"
        except Exception:
            return "✗ asr offline"
    if key == "llm_mode":
        nxt = {"local": "omni", "omni": "both", "both": "local"}.get(
            val, "both")
        try:  # /tmp mirror of the mode (read back by _mode() for the
              # "Local-LLM only" row) — engine POST above is the source of
              # truth, so a failed write must not kill the action.
            with open("/tmp/starlight_voice_mode", "w") as f:
                f.write(nxt)
        except OSError:  # noqa: S108 — app-owned, non-secret mode mirror
            pass
        return f"llm mode → {nxt} ✓"
    if key == "asr_device":
        # gpu → cpu → off → gpu. Units are mutually exclusive (Conflicts=)
        # — ONE start does the whole swap. NON-BLOCKING: systemctl start
        # waits for the model to load (up to 90-120s GPU). The PAGE's job
        # watcher keeps the row in 'switching…' until the unit is really
        # active — the ack here is instant so the UI never stalls.
        nxt = {"gpu": "cpu", "cpu": "off", "off": "gpu"}.get(val, "gpu")
        stop_u = "parakeet-asr" if nxt == "cpu" else "parakeet-cpu"
        start_u = "parakeet-cpu" if nxt == "cpu" else "parakeet-asr"
        subprocess.Popen(["systemctl", "--user", "stop", stop_u],
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        if nxt != "off":
            subprocess.Popen(["systemctl", "--user", "start", start_u],
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        return {"gpu": "asr → GPU (switching… loads ~2min)",
                "cpu": "asr → CPU (switching… ready ~15s)",
                "off": "asr off — VRAM freed"}[nxt] + " ✓"
    if key == "llm_device":
        nxt = {"gpu": "cpu", "cpu": "off", "off": "gpu"}.get(val, "gpu")
        stop_u = "starlight-llm" if nxt == "cpu" else "starlight-llm-cpu"
        start_u = "starlight-llm-cpu" if nxt == "cpu" else "starlight-llm"
        subprocess.Popen(["systemctl", "--user", "stop", stop_u],
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        if nxt != "off":
            subprocess.Popen(["systemctl", "--user", "start", start_u],
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        return {"gpu": "local llm → GPU (switching…)",
                "cpu": "local llm → CPU (switching…, 0 VRAM)",
                "off": "local llm off"}[nxt] + " ✓"
    if key == "tts_voices":
        on = val != "on"
        subprocess.Popen(["systemctl", "--user",
                          "restart" if on else "stop", "moonlight-tts"],
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return ("tts voices restarting in bg (~60s) ✓" if on
                else "tts voices off — ~3GB VRAM freed ✓")
    if key == "pocket":
        on = val != "on"
        subprocess.run(["systemctl", "--user",
                        "start" if on else "stop",
                        "pocket-tts", "pocket-persona-adapter"],
                       capture_output=True)
        return f"pocket workers {'on' if on else 'off'} ✓"
    if key == "mic":
        dev = "analog" if val == "default" else "default"
        return f"mic → {dev} (voice loop restarting)" if _post(
            "/mic", {"device": dev}) else "✗ engine offline"
    if key == "test_moon":
        return ("moonlight wake fired — speak now" if _post(
            "/wake/test", {"persona": "moonlight"}) else "✗ engine offline")
    if key == "test_zt":
        return ("zero_two wake fired — speak now" if _post(
            "/wake/test", {"persona": "zero_two"}) else "✗ engine offline")
    if key == "speak_test":
        ok = _post("/chat", {"text": "say hello", "persona": "moonlight",
                             "speak": True, "wait": False})
        return "qiqi speaking — listen" if ok else "✗ engine offline"
    if key == "speak_sad":
        r = _tts("/say", {"text": "Oh... I missed you so much. Where were you all day?",
                          "voice": "qiqi", "emotion": "sad", "play": True},
                 timeout=30)
        return "sad qiqi spoken ✓" if r is not None else "✗ tts offline"
    if key == "tts_hush":
        r = _tts("/stop", {})
        return "tts hushed ✓" if r is not None else "✗ tts offline"
    if key == "tts_preload":
        # warm both voices into VRAM → first reply is instant
        ok = all(_tts("/preload", {"voice": v}, timeout=60) is not None
                 for v in ("qiqi", "zero_two"))
        return "voices preloaded ✓" if ok else "✗ tts offline (VRAM?)"
    if key == "wake_replay":
        # 2026-09-24: real replay now — POST re-fires the last wake handler
        # (GET /debug/wake was telemetry-only and the old label lied).
        ok = _post("/debug/wake/replay", {})
        return ("last wake replayed ✓" if ok else "✗ engine offline / tts playing")
    if key == "ui_theme":
        from ..theme import ALL_THEMES
        cur = getattr(app, "theme", None) if app else None
        cur = cur or _ui_theme()  # module copy works with app=None (palette)
        names = [t.name for t in ALL_THEMES]
        nxt = names[(names.index(cur) + 1) % len(names)] \
            if cur in names else names[0]
        _ui_theme(nxt)
        if app is not None:  # reactive → UI thread (run() is a worker)
            app.call_from_thread(setattr, app, "theme", nxt)
        return f"ui theme → {nxt} ✓"
    if key == "refresh":
        from .. import cadence
        cadence.MS = cadence.next_ms(cadence.MS)
        if app is not None:
            cadence.after_run(key, app)
        return f"ui refresh → {cadence.MS}ms ✓"
    return f"✗ unhandled {key}"


# ---------------------------------------------------------------------------
# F5 v2 — CONTROL SURFACE, not a receipt wall.
#
# Everything below the marker is *presentation metadata + renderer*. It never
# invents an endpoint: every row keeps its registry key, every action still
# routes through run(), and every value shown is either the engine's /config
# or its live /stats reading.
#
#   P0 groups + index rail, collapsible      P5 preset bundles (p)
#   P1 sliders / enum pills                  P6 conflict review (v)
#   P2 status channels + legend              P7 dirty/ack gutter
#   P3 filter (/)                            P8 config-vs-actual tagging
#   P4 detail pane (d)                       P10 honest labels + flavour
# ---------------------------------------------------------------------------

# Registry key -> group. All 46 keys accounted for (asserted at import).
GROUP_OF = {
    # VOICES — who may speak, and how
    "voice_qiqi": "VOICES", "voice_zero_two": "VOICES", "voice_mi": "VOICES",
    "emotion": "VOICES", "tts_half": "VOICES", "tts_stream": "VOICES",
    "tts_engine": "VOICES", "tts_voices": "VOICES", "pocket": "VOICES",
    "tts_preload": "VOICES", "tts_hush": "VOICES",
    # WAKE — hearing her name
    "wake": "WAKE", "wake_sens": "WAKE", "wake_moon": "WAKE", "wake_zt": "WAKE",
    "clap": "WAKE", "wake_replay": "WAKE",
    "test_moon": "WAKE", "test_zt": "WAKE",
    # LISTENING — the capture + segmentation chain
    "vad_on": "LISTENING", "vad_sil": "LISTENING", "semantic": "LISTENING",
    "vad_gate_backend": "LISTENING", "mic": "LISTENING",
    "asr_device": "LISTENING", "asr_stream": "LISTENING",
    # BARGE-IN — interrupting each other
    "bi_rms": "BARGE-IN", "backchannel": "BARGE-IN", "aec": "BARGE-IN",
    "tts_streaming": "BARGE-IN",
    # ASSISTANT — the loop and its manners
    "voice_loop": "ASSISTANT", "predict": "ASSISTANT", "heartbeat": "ASSISTANT",
    "chat_speak": "ASSISTANT", "fast_reply": "ASSISTANT",
    "speak_test": "ASSISTANT", "speak_sad": "ASSISTANT",
    # BRAIN — the model and where it runs
    "llm_mode": "BRAIN", "llm_local_only": "BRAIN", "llm_device": "BRAIN",
    "llm_stream": "BRAIN", "llm_reasoning": "BRAIN",
    # IDENTITY — who is in the room
    "verify_on": "IDENTITY",
    # MEMORY — where the silicon goes
    "vram": "MEMORY",
    # INTERFACE — this shell only
    "refresh": "INTERFACE", "ui_theme": "INTERFACE",
}
GROUP_ORDER = ["VOICES", "WAKE", "LISTENING", "BARGE-IN", "ASSISTANT",
               "BRAIN", "IDENTITY", "MEMORY", "INTERFACE"]
GROUP_FLAVOUR = {
    "VOICES": "who is allowed to speak, and how she sounds doing it",
    "WAKE": "how clearly she has to hear her name before she answers",
    "LISTENING": "the raw chain: mic, noise gate, where a sentence ends",
    "BARGE-IN": "whether you can cut her off, and how loud you must be",
    "ASSISTANT": "the loop itself — listen, think, answer, stay out of it",
    "BRAIN": "which model answers, where it runs, how much it may think",
    "IDENTITY": "recognising the voice in the room before she replies",
    "MEMORY": "what is resident on the GPU right now",
    "INTERFACE": "this shell only — nothing here touches the engine",
}

# P1 sliders: lo, hi, step (read from run()), plus a reference tick.
SLIDERS = {
    "wake_moon": (0.10, 0.60, 0.05, 0.30),
    "wake_zt": (0.10, 0.60, 0.05, 0.15),
    "vad_sil": (0.3, 3.0, 0.1, 0.9),
    "bi_rms": (0.02, 0.20, 0.01, 0.06),
}
# P1 pills: the exact cycle walk() each key takes (from run()).
PILLS = {
    "wake_sens": ["high", "normal", "strict"],
    "tts_engine": ["sovits", "pocket"],
    "llm_mode": ["omni", "local", "both"],
    "asr_device": ["gpu", "cpu", "off"],
    "llm_device": ["gpu", "cpu", "off"],
    "mic": ["default", "analog"],
    # refresh / ui_theme derive their options from cadence.CYCLE and
    # theme.ALL_THEMES at paint time — hardcoding here went stale once already.

}

# P4 detail prose — what it does / touch when / what it costs / related.
DOCS = {
    "voice_qiqi": ("Park or unpark Qiqi in VRAM — the voice you hear by default.",
                   "She is silent and the GPU has the room for something else.",
                   "A model load. She will not answer for a few seconds.",
                   "voice_zero_two · voice_mi · tts_preload"),
    "voice_zero_two": ("Park or unpark Zero Two in VRAM.",
                       "You want her available before a session starts.",
                       "A model load, plus one more resident model.",
                       "voice_qiqi · voice_mi"),
    "voice_mi": ("Park or unpark Mi in VRAM.",
                 "You want her available before a session starts.",
                 "A model load, plus one more resident model.",
                 "voice_qiqi · voice_zero_two"),
    "emotion": ("CosyVoice reads [laughing] / [sighing] / [panic] tags in the reply.",
                "Replies sound flat, or every tag sings when it should not.",
                "Nothing — this is a text rule, hot.",
                "voice_qiqi · llm_reasoning"),
    "tts_half": ("fp16 weights for synthesis.",
                 "It is off and speech is slow.",
                 "A little accuracy in the audio. Usually free.",
                 "tts_engine · tts_preload"),
    "tts_stream": ("Send audio as it is synthesised instead of at the end.",
                   "Barge-in feels dead — you cannot interrupt a finished clip.",
                   "Nothing. This is the good setting.",
                   "bi_rms · backchannel · tts_streaming"),
    "tts_engine": ("Which engine speaks. Sovits carries the anime personas.",
                   "Sovits is at 100% and you still hear nothing — try pocket.",
                   "Nothing hot. The personas only exist on sovits.",
                   "pocket · voice_qiqi · tts_voices"),
    "tts_voices": ("Restart or stop the moonlight-tts service (port 9880).",
                   "Voices are unresponsive, or you need the ~3GB back.",
                   "Restart takes ~60s; every voice unloads and reloads.",
                   "pocket · tts_preload"),
    "pocket": ("Start or stop the pocket CPU workers (port 9881).",
               "You want synthesis off the GPU entirely.",
               "Slower, but it costs no VRAM.",
               "tts_engine · llm_device"),
    "tts_preload": ("Warm both voices into VRAM so the first reply is instant.",
                    "The first answer of a session is slow.",
                    "A load pass. Nothing toggles.",
                    "voice_qiqi · tts_half"),
    "tts_hush": ("Stop whatever is being synthesised right now.",
                 "She is talking and you want it to end.",
                 "Nothing. Pure control call.",
                 "bi_rms · tts_stream"),
    "wake": ("gated = one wake voice answers. listen-all = every armed voice.",
             "Two people share the desk, or she answers to the wrong name.",
             "Nothing. Hot.",
             "wake_sens · verify_on"),
    "wake_sens": ("How eager the matcher is. Sets both per-voice thresholds at once.",
                  "Reach for this before the per-voice sliders.",
                  "Nothing. Hot.",
                  "wake_moon · wake_zt"),
    "wake_moon": ("Wake threshold for Moonlight. Lower answers to a whisper.",
                  "She ignores you across the room, or wakes to the television.",
                  "Nothing. Hot.",
                  "wake_sens · wake_zt"),
    "wake_zt": ("Wake threshold for Zero Two.", "Same trade as Moonlight, for her.",
                "Nothing. Hot.", "wake_sens · wake_moon"),
    "clap": ("A clap can wake her, no words needed.",
             "You want a hands-free attention signal.",
             "Nothing. Hot.", "wake · test_moon"),
    "wake_replay": ("Re-fire the last wake event so you can see what it did.",
                    "A wake fired and you want to know how it scored.",
                    "Nothing. Control call.", "test_moon · test_zt"),
    "test_moon": ("Fire Moonlight's wake path and listen for her answer.",
                  "You changed a threshold and want proof it took.",
                  "A couple of seconds. Makes noise.", "wake_moon · test_zt"),
    "test_zt": ("Fire Zero Two's wake path.", "Same check, for her voice.",
                "A couple of seconds. Makes noise.", "wake_zt · test_moon"),
    "vad_on": ("Speech detection itself. Off means no listening at all.",
               "You want the microphone properly shut, not merely ignored.",
               "Nothing. Hot.", "voice_loop · vad_gate_backend"),
    "vad_sil": ("How long silence must last before a sentence counts as finished.",
                "She cuts you off mid-thought, or waits far too long.",
                "Nothing. Hot.", "semantic · voice_loop"),
    "semantic": ("Sentence boundary taken from meaning, not just silence.",
                 "She ends sentences too early on long thoughts.",
                 "Nothing. Hot.", "vad_sil"),
    "tts_streaming": ("The engine's own stream flag (:8760) — chunks audio to the loop as it is made.",
                      "Latency feels high, or a chunk boundary clips a word.",
                      "Nothing. Hot.", "tts_stream · bi_rms"),
    "vad_gate_backend": ("Read-only: which VAD the engine chose when it booted.",
                         "You want to know what is actually driving the gate.",
                         "Nothing to change here — boot-time decision.",
                         "vad_on"),
    "mic": ("Which capture pipewire opens.",
            "default = the device you last used, analog = the raw line-in.",
            "The voice loop restarts, so it drops a few seconds of audio.",
            "aec · vad_on"),
    "asr_device": ("Where recognition runs: gpu, cpu, or switched off.",
                   "The GPU is out of room, or recognition is too slow.",
                   "MODEL LOAD — several seconds while the unit comes up.",
                   "llm_device · vram"),
    "asr_stream": ("Emit partial transcripts while you are still talking.",
                   "The caption box sits blank until you finish.",
                   "Nothing. Hot.", "vad_sil · llm_stream"),
    "bi_rms": ("How loud you must be for barge-in to interrupt her.",
               "You cannot cut in — or a fan note cuts her off.",
               "Nothing. Hot. The engine adapts on top of this.",
               "backchannel · tts_stream"),
    "backchannel": ("Small earcons (mm-hm) while you speak, so you know she is listening.",
                    "The room feels dead while you are talking.",
                    "A little more noise on the channel.", "predict · bi_rms"),
    "aec": ("Echo cancellation — stops her hearing her own voice.",
            "She interrupts herself, or answers her own playback.",
            "Some CPU. Already cheap.", "mic · bi_rms"),
    "voice_loop": ("THE MASTER SWITCH. Off = she hears you and never answers.",
                   "You want a quiet house without killing the engine.",
                   "Nothing. Hot.", "predict · vad_on · chat_speak"),
    "predict": ("She may speak without being asked.",
                 "You do not want to be interrupted mid-task.",
                 "Nothing. Hot.", "heartbeat · backchannel"),
    "heartbeat": ("Periodic check-in when the room has been idle.",
                  "Silence feels like she has gone away.",
                  "Nothing. Hot.", "predict"),
    "chat_speak": ("Whether chat-mode replies are spoken aloud.",
                   "You want chat captions on screen but quiet.",
                   "Nothing. Hot.", "voice_loop · tts_stream"),
    "fast_reply": ("Answer from a template instead of the LLM on obvious inputs.",
                   "Replies feel slow on things she always says the same way.",
                   "Less varied answers. Latency drops.", "llm_reasoning"),
    "speak_test": ("Say a test line in Qiqi's voice.",
                   "You want to confirm synthesis works right now.",
                   "A few seconds of audio.", "speak_sad · tts_hush"),
    "speak_sad": ("Say the sad line — the emotion-tagging demo.",
                  "You want to see the emotion path working.",
                  "A few seconds of audio.", "emotion · speak_test"),
    "llm_mode": ("Which brain answers: omni, local, or both.",
                 "Omniroute routes by model name, so this re-points it.",
                 "Nothing hot. First token may be slower on local.",
                 "llm_device · llm_local_only"),
    "llm_local_only": ("Refuse the cloud model and fall back between local and omni.",
                       "You want nothing leaving the machine.",
                       "Nothing. Hot.", "llm_mode · llm_device"),
    "llm_device": ("Where the language model runs: gpu, cpu, or off.",
                   "You need VRAM back for a voice, or want more speed.",
                   "MODEL LOAD — several seconds.", "asr_device · vram"),
    "llm_stream": ("Stream tokens into the caption box as they arrive.",
                   "Captions land in one block at the end.",
                   "Nothing. Hot.", "llm_reasoning · chat_speak"),
    "llm_reasoning": ("Let the brain think before it answers.",
                      "Hard questions. Costs seconds, buys quality.",
                      "Noticeable delay before the first token.", "llm_stream · fast_reply"),
    "verify_on": ("Speaker verification: check the voice against the enrolled profile.",
                  "Two people share the room and she answers whoever speaks.",
                  "A little inference per utterance.", "wake · face"),
    "vram": ("The live VRAM map. Read-only here.",
             "You want to see what is resident and how much room is left.",
             "Opens nothing on its own — F1 carries the full budget view.",
             "asr_device · llm_device · tts_voices"),
    "refresh": ("How often the shell repaints.",
                "High ambient noise makes you want a steadier frame.",
                "Faster cadence costs CPU on the sphere repaint.", "ui_theme"),
    "ui_theme": ("Colour scheme for the whole shell.", "Preference only.",
                 "Nothing.", "refresh"),
}

# P5 bundles. (key, target value or None for a plain toggle-on, max cycles).
# None target = just make sure it is on. Every entry is a real registry key.
PRESET_BUNDLES = {
    "night": [("voice_loop", "on", 0), ("predict", "off", 0),
              ("backchannel", "off", 0), ("heartbeat", "off", 0),
              ("chat_speak", "off", 0)],
    "focus": [("predict", "off", 0), ("backchannel", "off", 0),
              ("llm_reasoning", "on", 0), ("clap", "off", 0)],
    "shared": [("wake", "listen-all", 1), ("verify_on", "on", 0),
               ("voice_qiqi", "on", 0), ("voice_zero_two", "on", 0)],
    "lab": [("aec", "off", 0), ("asr_stream", "on", 0),
            ("vad_on", "on", 0), ("semantic", "off", 0)],
}
PRESET_DESC = {
    "night": "she listens, never speaks unprompted, no earcons",
    "focus": "reasoning on, proactive and clap wake silenced",
    "shared": "both voices armed, every wake voice trusted, verification on",
    "lab": "clean capture path for the mic lab",
}

def _num(v, lo: float = 0.0) -> float:
    return _f(v, lo)        # one parser, kept under the name the page uses


def _wrap(s: str, w: int) -> list[str]:
    """Greedy word wrap for the detail pane (no textwrap import needed)."""
    w = max(12, _i(w, 12, 400))     # clamped int, no throwing conversion
    out, line = [], ""
    for word in str(s).split():
        if len(line) + len(word) + 1 > w:
            out.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    if line:
        out.append(line)
    return out or [""]


# P2 STATUS CHANNELS. /stats answers a different question to /config, and the
# old page compared them as if they were the same quantity — which flagged 21
# of 46 rows as "cfg != live" nonsense (config "on" vs port health "up"). Each
# live reading now declares WHICH channel it belongs to, and a row only shows
# a mismatch when both sides measure the same kind of thing:
#
#   health   up / down             — the port answers, or it does not
#   state    idle / live / speak   — what the engine is doing right now
#   reading  rms, score, level     — a measurement, config has no counterpart
#   value    number/enum config also sets — genuinely comparable
HEALTH, STATES = ("up", "down"), ("idle", "live", "quiet", "speak")


def _num_or_none(x):
    """None, not a default, when the value is not a number (channel tests)."""
    try:
        float(x if not isinstance(x, str) else x.strip().rstrip("s"))
    except (TypeError, ValueError):
        return None
    return _f(x, 0.0)


def live_channel(cfg: str, live: str) -> str:
    if not live or live == "—":
        return "none"
    lv = live.lower()
    if lv in HEALTH:
        return "health"
    if lv in STATES:
        return "state"
    if _num_or_none(cfg) is not None and _num_or_none(live) is not None:
        return "value"
    if _num_or_none(live) is not None:
        return "reading"
    return "value" if lv != cfg.lower() else "agree"


def disagrees(cfg: str, live: str) -> bool:
    """P8 — only when both sides are the same kind of quantity."""
    if live_channel(cfg, live) != "value":
        return False
    a, b = _num_or_none(cfg), _num_or_none(live)
    if a is not None and b is not None:
        return abs(a - b) > 0.005
    return cfg.strip().lower() != live.strip().lower()


def validate(rows: list) -> list[tuple]:
    """P6 — conflicts derived from the registry values themselves.

    Rules are behavioural, not stylistic: each one is a combination that
    makes the engine silently do nothing, all read from actions().
    """
    val = {k: v for _s, _l, v, _k, k in rows}
    def on(k):
        return str(val.get(k, "")).lower() in ("on", "up", "true")
    out = []
    if not on("voice_loop") and on("predict"):
        out.append(("warn", "proactive is on while the voice loop is off — "
                           "it can never fire"))
    if not on("vad_on") and on("voice_loop"):
        out.append(("warn", "speech detection is off, so the loop is armed "
                           "but deaf"))
    if not any(val.get(k) == "on" for k in ("voice_qiqi", "voice_zero_two",
                                            "voice_mi")):
        out.append(("warn", "no persona is loaded — she can think but not speak"))
    if _num(val.get("wake_moon"), 0.3) < 0.15 or _num(val.get("wake_zt"), 0.3) < 0.15:
        out.append(("warn", "wake threshold below 0.15 — the television will "
                           "wake her"))
    if _num(val.get("vad_sil"), 0.9) < 0.4:
        out.append(("warn", "a sentence ends on <0.4s of silence — she will "
                           "interrupt you"))
    if not on("aec"):
        out.append(("bad", "echo cancellation off — she can hear her own voice "
                           "and interrupt herself"))
    if not on("tts_stream") and on("tts_streaming"):
        out.append(("warn", "engine streaming is on but the TTS output is not "
                           "— barge-in cannot work"))
    if on("verify_on") and val.get("wake") == "listen-all":
        out.append(("warn", "listen-all trusts every armed wake voice while "
                           "speaker verification is on"))
    return out


def bundle_plan(name: str, rows: list) -> list[tuple]:
    """P5 — the keys a bundle still has to run to land its targets.

    Only keys whose current value already differs are returned, so applying
    a second time is a no-op instead of a pointless POST storm.
    """
    val = {k: v for _s, _l, v, _k, k in rows}
    plan = []
    for key, want, _cyc in PRESET_BUNDLES.get(name, []):
        cur = str(val.get(key, "")).lower()
        if want is None:
            if cur in ("on", "up"):
                continue
        elif cur == str(want).lower():
            continue
        plan.append((key, want))
    return plan


class PresetScreen(ModalScreen[str]):
    """P5 — the four bundles, with what each one is changing right now."""

    DEFAULT_CSS = """
    PresetScreen { align: center middle; }
    #preset-box {
        width: 62; height: auto; max-height: 20;
        padding: 1 2; background: $surface; border: round $accent;
    }
    """

    def __init__(self, rows: list) -> None:
        super().__init__()
        self._rows = rows

    def compose(self) -> ComposeResult:
        lines = ["[b]PRESETS[/]  [dim]enter apply · esc cancel[/]", ""]
        for name, desc in PRESET_DESC.items():
            pend = bundle_plan(name, self._rows)
            tag = (f"[{theme.ACCENT}]{len(pend)} to change[/]" if pend
                   else f"[{theme.HEALTHY}]already there[/]")
            lines.append(f"[bold {theme.NOVA}]{name:<7}[/] {desc[:34]}")
            lines.append(f"   {tag} [dim]{', '.join(k for k, _ in pend)[:46]}[/]")
        lines.append("")
        lines.append(f"[{theme.DIM}]a bundle only runs keys that differ; the "
                     f"2nd-voice guard still asks first[/]")
        yield Static("\n".join(lines), id="preset-box")

    def on_key(self, ev) -> None:
        if ev.key == "escape":
            self.dismiss(None)
            ev.stop()
            return
        low = ev.key.lower()
        if ev.key == "enter":
            names = list(PRESET_BUNDLES)
            pend = [n for n in names if bundle_plan(n, self._rows)]
            self.dismiss((pend or names)[0])
            ev.stop()
            return
        idx = {"1": 0, "2": 1, "3": 2, "4": 3}.get(low)
        if idx is None and low in PRESET_DESC:
            idx = list(PRESET_DESC).index(low)
        if idx is not None and idx < len(PRESET_BUNDLES):
            self.dismiss(list(PRESET_BUNDLES)[idx])
            ev.stop()


class SetKeyMapScreen(ModalScreen[None]):
    """The whole keyboard on screen (? overlay) — real modal, esc to close."""

    DEFAULT_CSS = """
    SetKeyMapScreen { align: center middle; }
    #set-keys {
        width: 74; height: auto; max-height: 100%;
        padding: 1 2; background: $surface; border: round $accent;
    }
    """

    KEYS = [
        ("↑↓", "move between knobs"),
        ("enter", "act on the marked row"),
        ("tab", "cycle its value"),
        ("←→", "step a slider / pill forward"),
        ("c", "collapse or open this group"),
        ("[  ]", "jump to the previous / next group"),
        ("/", "filter — type to narrow the whole surface"),
        ("d", "detail: what a knob does, when to touch, what it costs"),
        ("v", "conflicts: values that fight each other"),
        ("p", "presets — night / focus / shared / lab"),
        ("r", "reload from the engine, clears the ↻ marks"),
        ("?", "this list"),
        ("esc", "clear the filter, or back to the dashboard"),
    ]

    def compose(self) -> ComposeResult:
        rows = "\n".join(f"[b]{k:<8}[/]{d}" for k, d in self.KEYS)
        yield Static(f"[b]SETTINGS KEYS[/]\n{rows}\n"
                     f"[dim]esc close[/dim]", id="set-keys")

    def on_key(self, ev) -> None:
        if ev.key in ("escape", "question_mark"):
            self.dismiss(None)
            ev.stop()


class SettingsPage(Widget):
    """F5 v2 — a control surface, not a receipt wall.

    rail (P0 group index) | grouped collapsible rows (P1 sliders/pills) |
    detail + conflicts (P4/P6). One Static per row inside a VerticalScroll —
    the F3 recipe — so Textual scrolls the selection into view for us. The
    old page hand-painted one blob and needed a whole _top/_page pager to
    fake that; the pager is gone.

    Nothing here invents a control: every row keeps its registry key, every
    action still routes through run(), and every number shown is either the
    engine's /config value or its live /stats reading.
    """

    can_focus = True

    SPIN = "◐◑◒◓"
    # STAGE TEXT per action key (MOONLIGHT SPEC #8): what the pending spinner
    # is actually doing. Long stages are systemd/model work; a plain engine
    # POST falls back to "engine call".
    STAGES = {
        "asr_device": "swapping parakeet unit · model load",
        "llm_device": "swapping llm unit · model load",
        "tts_voices": "restarting moonlight-tts",
        "pocket": "starting pocket workers",
        "voice_qiqi": "loading voice → VRAM",
        "voice_zero_two": "loading voice → VRAM",
        "voice_mi": "loading voice → VRAM",
        "tts_preload": "warming voices → VRAM",
        "mic": "restarting voice loop",
        "speak_sad": "synthesizing (sad)",
        "speak_test": "synthesizing",
        "test_moon": "firing wake gate",
        "test_zt": "firing wake gate",
        "wake_replay": "replaying last wake",
    }
    # THREAD SAFETY (2026-09-11): _reload runs on a Textual worker while the
    # ack path and the 400ms tick mutate _pending from other threads. A lock
    # guard (RMW pairs are not atomic under the GIL) removes the torn-render
    # flake where the marker vanished mid-paint.
    _lock = threading.Lock()

    BINDINGS = [
        ("up", "move(-1)", "up"),
        ("down", "move(1)", "down"),
        ("enter", "act", "act"),
        ("tab", "act", "cycle"),
        ("left", "act", "−"),
        ("right", "act", "+"),
        ("c", "collapse", "collapse"),
        ("open_square_bracket", "jump_group(-1)", "prev group"),
        ("close_square_bracket", "jump_group(1)", "next group"),
        ("d", "pane('detail')", "detail"),
        ("v", "pane('review')", "conflicts"),
        ("p", "presets", "presets"),
        ("r", "reload", "reload"),
        ("question_mark", "keymap", "keys"),
        ("slash", "filter", "filter"),
        ("escape", "esc", "back"),
    ]

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._rows: list = []
        self._sel_keys: list = []
        self._sel = 0
        self._sel_key = ""
        self._pending: str | None = None
        self._pending_t0: float = 0.0
        self._spinner = 0
        self._tick_n = 0
        self._alive = True
        self._sig: tuple = ()
        self._n = {"on": 0, "off": 0, "lag": 0, "vis": 0, "tot": 0}
        self._shut: set = set()          # P0 collapsed groups (not _closed: MessagePump owns that)
        self._filter = ""                  # P3 search text
        self._pane = "detail"              # P4 detail | P6 review
        self._applied: dict = {}           # P7 key -> when you changed it
        self._preset = ""                  # P5 last bundle named
        self._confirm_key = ""             # 2nd-voice arm (policy unchanged)
        self._confirm_t0 = 0.0

    # -- layout ---------------------------------------------------------
    def compose(self) -> ComposeResult:
        with Vertical(id="set-wrap"):
            yield Static("", id="set-head")
            with Horizontal(id="set-body"):
                with Vertical(id="set-rail"):
                    yield Static("", id="set-rail-in")
                with Vertical(id="set-list-col"):
                    yield Input(placeholder="/ filter knobs", id="set-filter")
                    with VerticalScroll(id="set-list"):
                        pass                    # filled by _sync_rows()
                with Vertical(id="set-detail"):
                    yield Static("", id="set-doc")
            yield Static("", id="set-foot")

    def on_mount(self) -> None:
        # P9 opacity is CSS (#set-list background), not an inline override.
        if os.environ.get("TUI4_FROZEN") != "1":
            self.set_interval(0.4, self._tick_pending)

    def on_show(self) -> None:
        # FOCUS FIX (2026-09-11): action_page focuses the new page, but a boot
        # race can leave focus on the dash speak-input - then arrows/Enter type
        # into a hidden text field and the list "cannot be selected". The page
        # claims focus explicitly whenever it is shown.
        self._alive = True
        with contextlib.suppress(Exception):
            self.focus()
        _ui_theme(getattr(self.app, "theme", None) or None)   # row tracks app
        self.refresh_rows()

    def on_hide(self) -> None:
        self._alive = False

    def refresh_rows(self) -> None:
        if self._rows:      # instant: cached rows repaint now, reload in bg
            self._paint()
        self._reload()

    @work(thread=True, exclusive=True)
    def _reload(self) -> None:
        try:
            rows = actions(force=True)   # blocking /config + systemctl, worker
        except Exception:                 # engine down / systemd timeout
            if not self._rows:            # ROUND-3: offline first-paint used to
                self.app.call_from_thread(
                    self._dead, "engine :8760")   # hang on "Loading..."
            return
        with self._lock:
            self._rows = rows or []
        if self._rows:
            self.app.call_from_thread(self._paint)
        else:
            self.app.call_from_thread(self._dead, "no settings returned")

    def _dead(self, why: str) -> None:
        """Offline state: the shared dead chip, in place of the list."""
        with contextlib.suppress(Exception):
            self.query("#set-row").remove()
            self.query("#set-grp").remove()
            self._sig = ()
            self.query_one("#set-list", VerticalScroll).mount(
                Static(offline_line(why)))
            self.query_one("#set-foot", Static).update(
                f"[{theme.FAILED}]x[/] {why} - r retry - Esc dashboard")

    # -- the 0.4s heartbeat ---------------------------------------------
    def _tick_pending(self) -> None:
        if self._pending:      # keep elapsed-s / spinner alive while it runs
            self._spinner += 1
            self._paint()
        else:
            # LIVE COLUMN: /stats readouts every ~2s (the tick is 0.4s).
            # Repaint from the SAME rows - no /config, no systemctl, no row
            # count change, so selection can never jump under the arrow.
            self._tick_n += 1
            if self._tick_n % 5 == 0:
                self._stats_refresh()

    @work(thread=True, exclusive=True)
    def _stats_refresh(self) -> None:
        """Stats-only refresh for the live column (worker thread)."""
        try:
            s = ENGINE.stats() or {}
            live = _live_vals(s)
        except Exception:
            return
        _LIVE.clear()
        _LIVE.update(live)
        with contextlib.suppress(Exception):
            self.app.call_from_thread(self._paint)

    # -- P1 value rendering ---------------------------------------------
    @staticmethod
    def _strip(s) -> str:
        return str(s).split("\n", 1)[0].strip()

    def _opts(self, key: str) -> list[str]:
        """Pill vocabulary taken from the real cycle source, never guessed."""
        if key in PILLS:
            return PILLS[key]
        if key == "refresh":
            return [f"{m}ms" for m in cadence.CYCLE]
        if key == "ui_theme":
            return [t.name.replace("-", " ") for t in theme.ALL_THEMES]
        if key == "wake":
            return ["gated", "listen-all"]
        return []

    def _slider(self, key: str, val: str) -> str:
        """Position bar with a tick at the engine's own reference value.

        Forward-only by design: run() steps through cyc() and there is no
        reverse POST, so the bar shows where a value sits in its range rather
        than pretending to be draggable.
        """
        lo, hi, _stp, ref = SLIDERS[key]
        v = _num(val, lo)
        cells = 10
        pos = max(0, min(cells - 1, round((v - lo) / (hi - lo) * (cells - 1))))
        tick = max(0, min(cells - 1, round((ref - lo) / (hi - lo) * (cells - 1))))
        bar = "".join("┊" if i == tick and i != pos else
                      ("█" if i <= pos else "░") for i in range(cells))
        return f"[{theme.ACCENT}]{bar}[/] {val}"

    def _pills(self, key: str, val: str, on: bool, width: int) -> str:
        """Full option strip when it fits; 'current → next' when it does not.

        Seven theme names do not fit a 55-col list, and a clipped row is worse
        than a short one — the full vocabulary is still one Tab away and is
        listed in the detail pane.
        """
        opts = self._opts(key)
        cur = self._strip(val).lower().replace("-", " ")
        def hit_of(o):
            ol = o.lower()
            return ol == cur or cur.startswith(ol) or ol.startswith(cur)
        seg = []
        for o in opts:
            col = (theme.ACCENT if on else theme.NOVA) if hit_of(o) else theme.DIM
            seg.append(f"[{'bold ' if hit_of(o) else ''}{col}]{o}[/]")
        if sum(len(o) + 1 for o in opts) <= max(0, width):
            return " ".join(seg)
        names = list(opts)
        i = next((j for j, o in enumerate(names) if hit_of(o)), 0)
        cur_o, nxt = names[i], names[(i + 1) % len(names)]
        room = max(0, width - len(cur_o) - 2)
        if len(nxt) > room:                # drop the preview before the count
            return f"[{'bold ' if on else ''}{theme.NOVA}]{cur_o}[/]"
        return (f"[{'bold ' if on else ''}{theme.NOVA}]{cur_o}[/]"
                f" [{theme.DIM}]→ {nxt[:room]} {len(names)}[/]")

    def _gutter(self, row, live: dict) -> str:
        """P2/P7/P8 - one glyph carries the whole status story."""
        _sec, _lbl, val, act, key = row
        ago = self._applied.get(key)
        if ago is not None and time.time() - ago > 120:
            self._applied.pop(key, None)               # P7: the mark expires
            ago = None
        cfg = self._strip(val)
        lv = self._strip(live.get(key, "")) if live.get(key) else ""
        if act == "live":
            return f"[{theme.DIM}]·[/]"
        if key == self._pending:
            return f"[{theme.SOLAR}]~[/]"
        # P2: the gutter is the CONFIG channel. Port health and readings
        # live in the value cell — two glyphs on one row must never mean the
        # same thing twice (✗ as both "switch off" and "port down" read as a
        # contradiction on every voice row while TTS was cold).
        if disagrees(cfg, lv):
            return f"[{theme.SOLAR}]○[/]"              # P8 same channel, differ
        if ago is not None:
            return f"[{theme.ACCENT}]↻[/]"             # P7 you changed this
        if cfg in ("on", "up", "ok", "gpu", "high"):
            return f"[{theme.HEALTHY}]●[/]"
        if cfg in ("off", "down", "dead", "strict"):
            return f"[{theme.FAILED}]✗[/]"
        return f"[{theme.DIM}]◆[/]"

    def _value_cell(self, row, live: dict, on: bool, width: int) -> str:
        """Live reading owns the cell; the configured value rides behind it."""
        _sec, _lbl, val, act, key = row
        cfg = self._strip(val)
        if act == "cycle" and key in SLIDERS:
            return self._slider(key, cfg)
        if act == "cycle" and self._opts(key):
            return self._pills(key, cfg, on, width)
        if act == "live":
            return f"[{theme.MUTED}]{cfg[:max(8, width)]}[/]"
        raw = live.get(key, "")
        lv = self._strip(raw)
        if lv and lv != "—":
            if "\n" in str(raw) or len(lv) > 12:       # the VRAM strip
                return f"[{theme.MUTED}]{lv[:max(12, width - 8)]}[/]"
            room = max(4, width - len(lv) - 6)
            ch = live_channel(cfg, lv)
            if ch == "health":
                col = theme.HEALTHY if lv.lower() == "up" else theme.FAILED
                return f"[{col}]{lv}[/] [{theme.DIM}]· cfg {cfg[:room]}[/]"
            if ch == "state":
                return f"[{theme.MUTED}]{lv}[/] [{theme.DIM}]· cfg {cfg[:room]}[/]"
            if ch == "reading" and _num_or_none(cfg) is None:
                # mode row + a measurement: the mode is the config, so it gets
                # the room and the reading is dropped rather than truncating
                # "listen-all" down to a meaningless "listen-".
                if len(cfg) + len(lv) + 3 <= width:
                    return f"[{theme.MUTED}]{cfg}[/] [{theme.DIM}]▸ {lv}[/]"
                return f"[{theme.MUTED}]{cfg[:width]}[/]"
            return f"[{theme.MUTED}]{lv}[/]" + (
                f" [{theme.SOLAR}]· cfg {cfg[:room]}[/]"
                if disagrees(cfg, lv) else "")
        if act == "action":
            return f"[{theme.ACCENT}]→  run[/]"
        col = (theme.HEALTHY if cfg in ("on", "gpu", "up") else
               theme.FAILED if cfg in ("off", "strict") else
               theme.SOLAR if cfg in ("cpu", "listen-all") else theme.MUTED)
        return f"[{col}]{cfg[:max(8, width)]}[/]"
    # -- P0 index rail --------------------------------------------------
    def _paint_rail(self, rows: list) -> None:
        n = self._n
        lines = [f"[b {theme.NOVA}]GROUPS[/]", f"[{theme.DIM}][ ] jump[/]"]
        for g in GROUP_ORDER:
            cnt = sum(1 for r in rows if GROUP_OF.get(r[4], "") == g)
            if not cnt:
                continue
            here = GROUP_OF.get(self._sel_key, "") == g
            a = "▸" if g in self._shut else "▾"
            lbl = f"{a} {g[:10]:<10}"          # 12 + count(2) + space = 15 < 16
            lines.append(f"[bold {theme.ACCENT}] {lbl} [/]" if here
                         else f"[{theme.DIM}]{lbl} {cnt}[/]")
        lines += ["", f"[{theme.HEALTHY}]●[/] {n['on']} on",
                  f"[{theme.FAILED}]✗[/] {n['off']} off",
                  f"[{theme.SOLAR}]○[/] {n['lag']} cfg≠live",
                  f"[{theme.ACCENT}]↻[/] {len(self._applied)} changed"]
        if self._preset:
            lines += ["", f"[{theme.NOVA}]preset[/]",
                      f"[{theme.MUTED}]{self._preset}[/]"]
        self.query_one("#set-rail-in", Static).update("\n".join(lines))

    # -- P4/P6 detail + conflicts ---------------------------------------
    def _paint_detail(self, rows: list) -> None:
        w = 36
        if self._pane == "review":
            conf = validate(rows)
            out = [f"[b {theme.FAILED}]CONFLICTS[/]  "
                   f"[{theme.DIM}]d = settings[/]", ""]
            if not conf:
                out.append(f"[{theme.HEALTHY}]nothing conflicts[/]")
                out.append(f"[{theme.DIM}]every live value agrees with its "
                           f"config and with the other rows[/]")
            for sev, msg in conf:
                col = theme.FAILED if sev == "bad" else theme.SOLAR
                out.append(f"[{col}]•[/] " + "\n  ".join(_wrap(msg, w - 3)))
        else:
            d = DOCS.get(self._sel_key)
            lbl = next((self._strip(r[1]) for r in rows
                        if r[4] == self._sel_key), self._sel_key)
            grp = GROUP_OF.get(self._sel_key, "").lower()
            out = [f"[b]{lbl}[/]", f"[{theme.DIM}]{grp} · v conflicts[/]", ""]
            if not d:
                out.append(f"[{theme.DIM}]no notes for this row[/]")
            else:
                for line in _wrap(d[0], w):
                    out.append(f"[{theme.MUTED}]{line}[/]")
                out.append(f"[{theme.DIM}]touch when[/]")
                for line in _wrap(d[1], w - 2):
                    out.append(f" [{theme.MUTED}]{line}[/]")
                out.append(f"[{theme.DIM}]costs[/]")
                for line in _wrap(d[2], w - 2):
                    out.append(f" [{theme.SOLAR}]{line}[/]")
                if d[3]:
                    out.append(f"[{theme.DIM}]related[/]")
                    out.append(f" [{theme.ACCENT}]{d[3][:w - 2]}[/]")
        self.query_one("#set-doc", Static).update("\n".join(out))

    # -- the list -------------------------------------------------------
    def _sync_rows(self, rows: list) -> None:
        """One Static per row + one per group header, remounted only when the
        key set actually changed - a reload repaints, it does not rebuild."""
        rows = self._grouped(rows)
        sig = tuple(r[4] for r in rows)
        if sig == self._sig:
            return
        self.query("#set-row").remove()
        self.query("#set-grp").remove()
        host = self.query_one("#set-list", VerticalScroll)
        kids: list = []
        cur = None
        for r in rows:
            g = GROUP_OF.get(r[4], "")
            if g != cur:
                cur = g
                kids.append(Static("", classes="set-grp", id=f"set-g-{g}"))
            kids.append(Static("", classes="set-row", id=self._rid(r[4])))
        host.mount(*kids)
        self._sig = sig

    @staticmethod
    def _grouped(rows: list) -> list:
        """Registry rows in canonical group order (stable inside a group).

        Derived from GROUP_ORDER, not from the registry's own section order,
        so a group is contiguous and its header is mounted exactly once.
        """
        rank = {g: i for i, g in enumerate(GROUP_ORDER)}
        return sorted(rows, key=lambda r: rank.get(GROUP_OF.get(r[4], ""), 99))

    @staticmethod
    def _rid(key: str) -> str:
        return "set-r-" + key.replace("_", "-")

    def _rows_view(self) -> list:
        with self._lock:
            return list(self._rows)

    def _paint(self) -> None:
        rows = self._rows_view()
        if not rows:
            return
        self._sync_rows(rows)
        rows = self._grouped(rows)
        live = dict(_LIVE)
        f = self._filter.strip().lower()
        # SELECTION BY KEY, never by index: an off-screen reload or a collapse
        # can no longer drop the marker onto an unrelated row.
        self._sel_keys = [r[4] for r in rows
                          if r[3] in ("toggle", "cycle", "action")]
        if not self._sel_keys:
            return
        if self._sel_key not in self._sel_keys:
            self._sel_key = self._sel_keys[min(self._sel, len(self._sel_keys) - 1)]
        self._sel = self._sel_keys.index(self._sel_key)

        n = {"on": 0, "off": 0, "lag": 0, "vis": 0, "tot": len(rows)}
        hidden: dict = {}
        try:
            avail = self.query_one("#set-list", VerticalScroll).content_region.width
        except Exception:
            avail = 58
        widest = max(len(self._strip(r[1])) for r in rows)
        lbl_w = max(12, min(32, widest, avail - 22))
        val_w = max(8, avail - lbl_w - 8)    # gutter+marker+3 gaps+1 spare
        for r in rows:
            _sec, lbl, val, act, key = r
            g = GROUP_OF.get(key, "")
            if act == "toggle":
                n["on" if val == "on" else "off"] += 1
            lv = self._strip(live.get(key, "")) if live.get(key) else ""
            if lv and lv != "—" and act != "live" \
                    and disagrees(self._strip(val), lv):
                n["lag"] += 1
            hay = f"{self._strip(lbl)} {g} {key} {self._strip(val)}".lower()
            off = (g in self._shut and not f) or bool(f and f not in hay)
            hidden[key] = off
            w = self.query_one(f"#{self._rid(key)}", Static)
            if off:
                w.add_class("hidden")
                continue
            w.remove_class("hidden")
            n["vis"] += 1
            on = key == self._sel_key
            if key == self._pending:
                sp = self.SPIN[self._spinner % 4]
                secs = max(0, round(time.time() - self._pending_t0))
                w.update(f"[{theme.SOLAR}]{sp} "
                         f"{self.STAGES.get(key, 'engine call')} · {secs}s …[/]")
                continue
            gut = self._gutter(r, live)
            mk = {"toggle": " ", "cycle": "⟳", "action": "", "live": "·"}[act]
            nm = self._strip(lbl)
            if len(nm) > lbl_w:            # a format spec pads, never clips
                nm = nm[:max(3, lbl_w - 1)] + "…"
            nm = f"[bold]{nm}[/]" if on else nm
            line = (f"{gut} [{theme.NOVA}]{mk}[/] {nm:<{lbl_w}} "
                    f"{self._value_cell(r, live, on, val_w)}")
            if on:
                sub = self.STAGES.get(key) or {
                    "toggle": "enter flips it",
                    "cycle": "tab or ←→ steps it",
                    "action": "enter runs it",
                    "live": "read-only telemetry"}[act]
                line += f"\n [{theme.DIM}]▸ {sub}[/]"
            w.update(line)

        # Walk the headers that were actually mounted instead of querying one
        # guessed id per group (NoMatches on an empty group used to be swallowed
        # by except/continue, which hid real mount failures).
        for h in self.query(".set-grp"):
            g = h.id.split("set-g-", 1)[1]
            keys = [r[4] for r in rows if GROUP_OF.get(r[4], "") == g]
            vis = sum(1 for k in keys if not hidden.get(k, True))
            if not vis:
                h.add_class("hidden")
                continue
            h.remove_class("hidden")
            closed = g in self._shut and not f
            a = "▸" if closed else "▾"
            here = GROUP_OF.get(self._sel_key, "") == g
            head = (f"[bold {theme.NOVA}]{a} {g}[/]" if here
                    else f"[{theme.NOVA}]{a} {g}[/]")
            head += f" [{theme.DIM}]{vis}/{len(keys)}[/]"
            flavour = GROUP_FLAVOUR.get(g, "")
            h.update(head if closed else
                     head + f"\n [{theme.DIM}]{flavour[:max(0, avail - 2)]}[/]")

        conf = validate(rows)
        self._n = n
        self._paint_rail(rows)
        self._paint_detail(rows)
        head = (f"[b]SETTINGS[/]  [{theme.HEALTHY}]●[/] on  "
                f"[{theme.FAILED}]✗[/] off  [{theme.SOLAR}]○[/] cfg≠live  "
                f"[{theme.ACCENT}]↻[/] changed  [{theme.SOLAR}]~[/] in flight")
        if conf:
            head += (f"  [{theme.FAILED}]⚠ {len(conf)} conflict"
                     f"{'s' if len(conf) > 1 else ''}[/] [dim]v[/]")
        if self._preset:
            head += f"  [{theme.NOVA}]preset {self._preset}[/]"
        if f:
            head += f"  [{theme.ACCENT}]/{f}[/] [dim]{n['vis']} match[/]"
        if self._alive:
            self.query_one("#set-head", Static).update(head)
            self.query_one("#set-foot", Static).update(
                f"[{theme.DIM}]{n['vis']} shown · {n['on']} on · {n['off']} off · "
                f"{n['lag']} cfg≠live · {len(self._shut)} collapsed[/]   "
                f"[{theme.DIM}]? for every key[/]")
        with contextlib.suppress(Exception):
            self.query_one(f"#{self._rid(self._sel_key)}",
                           Static).scroll_visible()

    def paint_text(self) -> str:
        """Flat dump of every painted line - the smoke/snapshot probe.

        The page is a Widget now (three panes of per-row Statics, so Textual
        can scroll the selection), which means there is no single `renderable`
        blob to read. This is the one accessor that gives the whole surface as
        text, and it reads the widgets themselves - nothing is re-derived, so
        what the gate asserts is what the screen shows.
        """
        with contextlib.suppress(Exception):
            self._paint()
        parts = []
        for wid in ("#set-head", "#set-rail-in", "#set-doc", "#set-foot"):
            with contextlib.suppress(Exception):
                parts.append(str(self.query_one(  # pi-lens-ignore: python-sql-injection
                    wid, Static).renderable))
        for w in self.query(Static):  # pi-lens-ignore: python-sql-injection
            if w.has_class("set-row") or w.has_class("set-grp"):
                parts.append(str(w.renderable))
        return "\n".join(p for p in parts if p and p != "None")

    # -- the action path ------------------------------------------------
    def _act(self, key: str) -> None:
        row = next((r for r in self._rows_view() if r[4] == key), None)
        if not row:
            return
        if row[3] == "live":
            self._clear_pending(f"{key} is read-only telemetry")
            return
        self._do_action(key)

    @work(thread=True, exclusive=True)
    def _do_action(self, key: str) -> None:
        import time as _t

        from . import settings
        # 2ND-VOICE CONFIRM (user policy 2026-09-23): the guard returns
        # '⚠ confirm|<ctx>' instead of enabling. First Enter arms (warning +
        # countdown in the ack); the NEXT Enter on the same row forces.
        force = getattr(self, "_confirm_key", "") == key and \
            _t.time() - getattr(self, "_confirm_t0", 0.0) < 20.0
        self._confirm_key = ""
        # LIVE FEEDBACK: the row goes spinner+elapsed-s while it runs.
        self._pending = key
        self._pending_t0 = _t.time()
        with contextlib.suppress(Exception):
            self.app.call_from_thread(self._paint)
        if force:
            settings._FORCED["key"] = key          # consumed once by run()
        ack = settings.run(key, app=self.app)      # blocking
        if isinstance(ack, str) and ack.startswith(settings.CONFIRM_2VOICE):
            ctx = ack.split("|", 1)[1] if "|" in ack else "?"
            self._confirm_key, self._confirm_t0 = key, _t.time()
            ack = (f"⚠ 2nd voice → KV ctx {ctx} floor + LLM restart. "
                   f"ENTER again within 20s to confirm · any other key cancels")
        # OWNERSHIP: on the watched path the WATCHER owns _pending (the old
        # code cleared it here, and that wipe beat the watcher's set ->
        # progress died after ~1s, the "1ms flash" bug). While watching, skip
        # refresh_rows(): _reload is an exclusive worker that would kill this
        # one mid-watch.
        # Readiness = the service's OWN health endpoint, not systemctl state
        # (Type=simple units read 'active' the moment the process spawns - the
        # model is still loading for ~100s GPU / ~5s CPU).
        targets = {"asr_device": {"GPU": ("http://127.0.0.1:8766/health",
                                          "parakeet-asr"),
                                  "CPU": ("http://127.0.0.1:8766/health",
                                          "parakeet-cpu")},
                   "llm_device": {"GPU": ("http://127.0.0.1:8081/health",
                                          "starlight-llm"),
                                  "CPU": ("http://127.0.0.1:8081/health",
                                          "starlight-llm-cpu")}}
        if key in targets:
            target = "GPU" if "GPU" in ack else ("CPU" if "CPU" in ack else None)
            if target:
                url, unit = targets[key][target]
                self.app.call_from_thread(self.app.flash, ack[:60])
                self._watch_health(url, unit, target, key)
                return
        self._pending = None
        if isinstance(ack, str) and not ack.startswith("✗") and "confirm" not in ack:
            self._applied[key] = _t.time()          # P7 dirty mark
        self.app.call_from_thread(self._clear_pending, ack[:60])
        self.refresh_rows()

    def _watch_health(self, url: str, unit: str, target: str,
                      key: str) -> None:
        """Poll the unit's own health endpoint until it answers."""
        import json as _json
        import time as _t
        import urllib.request as _ur
        self._pending = key
        self._pending_t0 = _t.time()
        from ..engine import clear_alert, set_alert
        who = key.split("_")[0]
        set_alert(who, target, "loading")
        deadline = _t.time() + 300
        if not url.startswith(("http://127.0.0.1:", "http://localhost:")):
            return                       # loopback health probes only, by design
        while _t.time() < deadline:
            ok = False
            # pi-lens-ignore: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
            try:
                with _ur.urlopen(url, timeout=2) as r:
                    ok = _json.loads(r.read()).get("status") == "ok"
            except Exception:
                ok = False
            if ok:
                self._pending = None
                self._applied[key] = _t.time()
                self.app.call_from_thread(self._settle_alert,
                                          f"{target} {who} ready ✓")
                return
            self._paint_async()
            _t.sleep(1)
        self._pending = None
        clear_alert()
        self.app.call_from_thread(
            self._clear_pending,
            f"⏳ {target} still loading after 5min — check F3/F6")

    def _paint_async(self) -> None:
        with contextlib.suppress(Exception):
            self.app.call_from_thread(self._paint)

    def _settle_alert(self, ack: str) -> None:
        self._clear_pending(ack)
        self.refresh_rows()

    def _clear_pending(self, ack: str) -> None:
        self._pending = None
        with contextlib.suppress(Exception):
            self.app.flash(ack)
        self._paint()

    # -- keyboard -------------------------------------------------------
    def action_move(self, step: int) -> None:
        if not self._sel_keys:
            return
        self._sel = max(0, min(len(self._sel_keys) - 1, self._sel + step))
        self._sel_key = self._sel_keys[self._sel]
        self._paint()                     # instant - no reload on an arrow

    def action_act(self) -> None:
        self._act(self._sel_key)

    def action_collapse(self) -> None:
        g = GROUP_OF.get(self._sel_key, "")
        if g:
            (self._shut.discard if g in self._shut
             else self._shut.add)(g)
            self._paint()

    def action_jump_group(self, step: int) -> None:
        gs = [g for g in GROUP_ORDER
              if any(GROUP_OF.get(k, "") == g for k in self._sel_keys)]
        if not gs:
            return
        cur = GROUP_OF.get(self._sel_key, gs[0])
        tgt = gs[((gs.index(cur) if cur in gs else 0) + step) % len(gs)]
        self._shut.discard(tgt)
        nxt = next((k for k in self._sel_keys if GROUP_OF.get(k, "") == tgt), "")
        if nxt:
            self._sel_key = nxt
            self._sel = self._sel_keys.index(nxt)
            self._paint()

    def action_pane(self, which: str) -> None:
        self._pane = which if self._pane != which else "detail"
        self._paint()

    def action_reload(self) -> None:
        self._applied.clear()             # P7: r = tell me the truth again
        self.refresh_rows()

    def action_filter(self) -> None:
        inp = self.query_one("#set-filter", Input)
        inp.display = True
        inp.focus()

    def on_input_changed(self, ev: Input.Changed) -> None:
        if ev.input.id != "set-filter":
            return
        self._filter = ev.value
        self._paint()

    def on_input_submitted(self, ev: Input.Submitted) -> None:
        if ev.input.id != "set-filter":
            return
        ev.input.display = False
        self.focus()
        self._paint()

    def action_esc(self) -> None:
        inp = self.query_one("#set-filter", Input)
        if self._filter or inp.display:   # / first clears, then leaves
            self._filter = ""
            inp.value = ""
            inp.display = False
            self.focus()
            self._paint()
            return
        self._confirm_key = ""            # leaving cancels a pending arm
        self.app.action_page("dash")

    def action_keymap(self) -> None:
        # ModalScreen (not a mounted child): `?` is bound app-wide to help,
        # so it has to be pushed as a screen the page can shadow.
        if not isinstance(self.app.screen, ModalScreen):
            self.app.push_screen(SetKeyMapScreen())

    def on_key(self, ev) -> None:
        if ev.key != "enter":             # any other key disarms a 2-voice arm
            self._confirm_key = ""

    # -- P5 presets -----------------------------------------------------
    def action_presets(self) -> None:
        self.app.push_screen(PresetScreen(self._rows_view()), self._pick_preset)

    def _pick_preset(self, name) -> None:
        if not name:
            return
        self._preset = name
        plan = bundle_plan(name, self._rows_view())
        if not plan:
            self._clear_pending(f"preset {name} already active")
            return
        self._run_preset([k for k, _ in plan])

    @work(thread=True, exclusive=True)
    def _run_preset(self, keys: list) -> None:
        """Apply a bundle through run(), one key at a time.

        Deliberately sequential and deliberately not atomic: each key posts
        the same endpoint Enter would, so a half-applied bundle is a bundle
        you can see the rest of, not a rolled-back mystery. The 2nd-voice
        guard still fires on its own row - a preset never overrides it.
        """
        import time as _t

        from . import settings
        for key in keys:
            self._pending = key
            self._pending_t0 = _t.time()
            with contextlib.suppress(Exception):
                self.app.call_from_thread(self._paint)
            ack = settings.run(key, app=self.app)
            if isinstance(ack, str) and ack.startswith(settings.CONFIRM_2VOICE):
                self._pending = None
                self.app.call_from_thread(
                    self._clear_pending,
                    "⚠ preset stopped — a voice needs your confirm on its row")
                self.refresh_rows()
                return
            self._pending = None
            if isinstance(ack, str) and not ack.startswith("✗"):
                self._applied[key] = _t.time()
        self.app.call_from_thread(self._clear_pending,
                                  f"preset {self._preset} applied")
        self.refresh_rows()
