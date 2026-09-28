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
from textual.widgets import Static

from .. import cadence, theme
from ..engine import ENGINE
from ..theme import STATUS_GLYPH, offline_line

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
    try:
        v = float(x)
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


class SettingsPage(Static):
    """F5 — every registry row, enter toggles / cycles, r re-reads.

    Selection is INSTANT: cached rows repaint on every arrow key; the
    (blocking) engine/systemctl reload runs in the background and lands
    silently. No more arrow-past-the-end or frozen-feeling navigation.
    """

    can_focus = True

    def __init__(self, **kw) -> None:
        super().__init__("[b]SETTINGS[/b]\n\n  ◌ Loading live configuration…", **kw)
        self._sel = 0
        self._rows: list = []
        self._pending: str | None = None   # key running right now
        self._pending_t0: float = 0.0
        self._spinner = 0
        self._top = 0  # PAGER: first visible line (Static can't scroll)
        if os.environ.get("TUI4_FROZEN") != "1":
            self._live = self.set_interval(0.4, self._tick_pending)

    def on_show(self) -> None:
        # FOCUS FIX (2026-09-11): action_page focuses the new page, but a
        # boot race can leave focus on the dash speak-input — then ↑↓/Enter
        # type into a hidden text field and the settings list "can't be
        # selected". The page claims focus explicitly when shown.
        with contextlib.suppress(Exception):
            self.focus()
        _ui_theme(getattr(self.app, "theme", None) or None)  # row tracks app
        self.refresh_rows()

    def refresh_rows(self) -> None:
        if self._rows:  # instant: cached rows repaint now, reload in bg
            self._paint()
        self._reload()

    @work(thread=True, exclusive=True)
    def _reload(self) -> None:
        try:
            rows = actions(force=True)  # blocking /config + systemctl — worker thread
        except Exception:  # engine down / systemd timeout — show dead chip
            if not self._rows:
                # ROUND-3 (spec C, audit item 1c): offline first-paint used
                # to hang on "◌ Loading…" when actions() raised; now renders
                # the shared dead-state chip + retry path.
                self.app.call_from_thread(
                    self.update,
                    "[b]SETTINGS[/b]\n\n  "
                    + offline_line("engine :8760")
                    + "\n\n  Press R to retry · Esc for dashboard")
            return
        with self._lock:
            self._rows = rows or []
        if self._rows:
            self.app.call_from_thread(self._paint)
        else:
            self.app.call_from_thread(
                self.update,
                "[b]SETTINGS[/b]\n\n  "
                + offline_line("no settings returned")
                + "\n\n  Press R to retry · Esc for dashboard")

    SPIN = "◐◑◒◓"
    # STAGE TEXT per action key (MOONLIGHT SPEC #8, 2026-09-28): what the
    # pending spinner is actually doing. Long stages are the systemd/model
    # work; a plain engine POST falls back to "engine call".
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
    # THREAD SAFETY (2026-09-11): _reload runs on a Textual worker while
    # the ack path + 400ms UI tick mutate _pending from other threads.
    # A lock guard (RMW pairs aren't atomic under the GIL) removes the
    # torn-render flake where the arrow vanished mid-paint.
    _lock = threading.Lock()

    def _paint(self) -> None:
        """Render from self._rows — selection updates are instant.

        SINGLE SELECTION MODEL: _sel indexes selectable rows only
        (toggle/cycle/action); section headers and the pending spinner
        can no longer disagree about which row the arrow is on (the
        2026-09-11 F5 bug: arrow pointed at nothing after a reload
        shifted the index space).
        """
        with self._lock:
            rows = list(self._rows)
            pending, t0 = self._pending, self._pending_t0
            spinner = self._spinner
        if not rows:
            return
        # MOONLIGHT SPEC #6 v3 (2026-09-28): sections render in stable
        # alphabetical order, not registry-dict order — the old order
        # jumped around as new sections were added. sorted() is stable
        # so rows inside a section keep their registry order; goldens
        # stay deterministic (frozen mode + fixed key order).
        rows = sorted(rows, key=lambda r: r[0])
        selectable = [r for r in rows if r[3] in ("toggle", "cycle", "action")]
        if not selectable:
            return
        # SELECTION BY KEY (v3): _sel is an index into the (now-sorted)
        # selectable list; re-anchor to the previously-selected key when
        # it still exists so an off-screen reload or a re-sort can no
        # longer drop the arrow onto an unrelated row. Falls back to clamp.
        _keys = [r[4] for r in selectable]
        _prev = getattr(self, "_sel_key", "")
        if _prev in _keys:
            self._sel = _keys.index(_prev)
        elif self._sel >= len(selectable) or self._sel < 0:
            self._sel = max(0, min(len(selectable) - 1, self._sel))
        sel_key = selectable[self._sel][4]  # identity by action key
        self._sel_key = sel_key  # remembered for the next paint
        out = ["[b]SETTINGS[/b] — enter toggle · tab cycle · PgUp/Dn scroll", ""]
        sec = None
        # DYNAMIC LABEL COLUMN (2026-09-21): 26 was hardcoded; the wake-switch
        # label ("Wake switch (gated ↔ listen-all)", 31 chars) overflowed it and
        # pushed that row's value/live columns right — the grid read ragged.
        # Width now tracks the longest label, so any future long row stays aligned.
        lbl_w = max([len(r[1]) for r in rows] + [26])
        _pend_idx = None  # row index of the pending spinner (footer anchor)
        # MOONLIGHT SPEC #9 (2026-09-28): row-state counters for the
        # always-on footer. on/off come from the configured value (what
        # the row is set to), live from rows showing a live reading.
        _n_on = _n_off = _n_live = 0
        for s, lbl, val, kind, key in rows:
            if s != sec:
                if sec is not None:
                    out.append("")            # dim break between groups
                    # MOONLIGHT SPEC #3 v2 (2026-09-21): rule derives from
                    # the grid itself — lbl_w + pill(10) + gutters(4), capped
                    # 60 — NOT a terminal query. Same number every render
                    # incl. frozen mode (goldens deterministic); matches the
                    # widest row's real extent by construction.
                    rule_w = min(60, lbl_w + 14)
                    out.append(f"[{theme.DIM}]{'─' * rule_w}[/{theme.DIM}]")
                sec = s
                out.append(f"[{theme.DIM}]{s}[/{theme.DIM}]")
            if kind not in ("toggle", "cycle", "action"):
                continue  # section-header pseudo rows get no arrow
            cur = "▸ " if key == sel_key else "  "
            # SWITCH STYLE (2026-09-11): kind-colored pills. toggle =
            # green/red live state, cycle = violet value, action = cyan →,
            # device rows get gpu=green cpu=amber off=dim so the trio reads
            # apart at a glance.
            # MOONLIGHT SPEC #2 v2 (2026-09-21): cycle rows glow ◆ in NOVA
            # ONLY when the user deviated from the default (held choice =
            # a decision, not ambient state); at-default cycles sit DIM "·".
            # Unmapped cycle keys stay DIM by design — thresholds deviate by
            # purpose, they should never look "selected". ◉/✗ stay binary;
            # device rows keep their gpu/cpu/off trio.
            _CYCLE_DEFAULTS = {"tts_engine": "sovits", "llm_mode": "omni",
                               "wake_sens": "high", "asr_device": "gpu",
                               "llm_device": "gpu", "pocket": "gpu"}
            if kind == "cycle":
                # v2.1 (Moonlight self-catch): unmapped cycle keys (the
                # threshold rows) must stay DIM "·" — .get(key) returned
                # None for them, so "val != None" was always True and every
                # threshold row glowed ◆ as a held choice. Only keys IN the
                # map can deviate; unknown keys are dim by definition.
                glyph = ("◆" if (key in _CYCLE_DEFAULTS
                                 and str(val) != _CYCLE_DEFAULTS[key])
                         else "·")
            else:
                glyph = (STATUS_GLYPH["ok"]
                         if val in ("on", "high", "gpu") else
                         STATUS_GLYPH["err"] if val in ("off", "strict")
                         else "·")
            gcol = (theme.HEALTHY if glyph == STATUS_GLYPH["ok"] else
                    theme.FAILED if glyph == STATUS_GLYPH["err"] else
                    theme.NOVA if glyph == "◆" else
                    theme.MUTED)
            if kind == "toggle" and val == "on":
                _n_on += 1
            elif kind == "toggle" and val == "off":
                _n_off += 1
            if kind == "action":
                vcol, vtxt = theme.ACCENT, "→  run"
            elif val in ("gpu", "cpu", "off"):
                vcol = {"gpu": theme.HEALTHY, "cpu": theme.SOLAR,
                        "off": theme.DIM}[val]
                vtxt = val
            elif val in ("on", "high"):
                vcol, vtxt = theme.HEALTHY, val
            elif val in ("off", "strict"):
                vcol, vtxt = theme.FAILED, val
            elif kind == "cycle":
                vcol, vtxt = theme.NOVA, val
            else:
                vcol, vtxt = theme.MUTED, val
            # MOONLIGHT SPEC #6 v3 (2026-09-28): single arrow for action
            # rows — the pill already reads "→  run", the old extra mark
            # column drew a second arrow on the same row.
            mark = {"toggle": " ", "cycle": f"[{theme.NOVA}]⟳[/{theme.NOVA}]",
                    "action": ""}[kind]
            # LIVE-PRIMARY VALUE (MOONLIGHT SPEC #7, 2026-09-28): the pill
            # shows what the engine is DOING right now (from /stats, see
            # _live_vals); the configured value demotes to a dim "cfg"
            # suffix. Live wins; with no live reading the config value
            # stays the pill. Long readouts (the VRAM budget strip) keep
            # the trailing column — they would break the 10-wide grid.
            lv = _LIVE.get(key, "—")
            lv_s = ""
            if lv != "—" and len(lv) <= 10 and kind != "live":
                vcol, vtxt = theme.MUTED, lv
                if str(val) != lv:
                    lv_s = f"[{theme.DIM}]· cfg {val}[/{theme.DIM}]"
                elif kind in ("toggle", "cycle", "action"):
                    _n_live += 1
            elif lv != "—":
                # PHANTOM GUTTER FIX (2026-09-21, Moonlight spec #1): the
                # old dim "— " placeholder rendered even when a row had no
                # live value, adding a trailing gutter — rows with live
                # data sat at a different right edge than rows without.
                lv_s = f"[{theme.MUTED}]· {lv}[/{theme.DIM}]"
            # MOONLIGHT SPEC #5 (2026-09-21): selected row's label bold —
            # bold markup is zero-width in Rich, and the pad is computed
            # on the VISIBLE length so the label column stays exact.
            lbl_txt = f"[b]{lbl}[/b]" if key == sel_key else lbl
            pad = " " * max(0, lbl_w - len(lbl))
            line = (f"{cur}[{gcol}]{glyph}[/{gcol}] {lbl_txt}{pad} "
                    f" [{vcol}]{vtxt:>10}[/{vcol}]  {mark}{lv_s}")
            if pending == key:  # LIVE ACTION FEEDBACK
                sp = self.SPIN[spinner % len(self.SPIN)]
                dt = time.time() - t0
                # STAGE TEXT (MOONLIGHT SPEC #8, 2026-09-28): a bare
                # "⏳ 43s" never said WHAT was happening; the stage map
                # names the work (unit swap, model load, VRAM warm).
                stage = self.STAGES.get(key, "engine call")
                line = (f"{cur}[{theme.SOLAR}]{sp} {lbl:<{lbl_w}} {val:>10}"
                        f"  {stage} ⏳ {dt:.0f}s[/{theme.SOLAR}]")
            out.append(line)
            if pending == key:
                _pend_idx = len(out) - 1   # for off-screen pending footer
        if pending:
            if pending in ("asr_device", "llm_device", "tts_voices"):
                out.append("")
                out.append(f"  [{theme.DIM}]systemd job running — swap "
                           f"completes in background, GPU state refreshes "
                           f"on next R[/{theme.DIM}]")
            elif time.time() - t0 > 3:
                out.append("")
                out.append(f"  [{theme.DIM}]waiting on engine :8760 …"
                           f"[/{theme.DIM}]")
        # PAGER WINDOWING (2026-09-13): a Static reports max_scroll_y==0,
        # so the old full-blob render clipped the bottom rows off-screen
        # (user could never reach the tail of the list). Draw ONE viewport
        # of lines, keep the ▸ cursor inside it, PgUp/PgDn/Home/End page.
        try:
            vh = self.parent.content_region.height
        except Exception:
            vh = 40
        h = max(6, vh - 3)   # -3: the counts footer is ALWAYS on screen now
        sel = next((i for i, ln in enumerate(out) if ln.startswith("▸")), 0)
        if sel < self._top:
            self._top = sel
        elif sel >= self._top + h:
            self._top = sel - h + 1
        self._top = max(0, min(self._top, max(0, len(out) - h)))
        head, tail = out[:self._top], out[self._top + h:]
        page = "\n".join(out[self._top:self._top + h])
        # MOONLIGHT SPEC #9 (2026-09-28): the counts footer is always on
        # screen (F3-style), not just when scrolled — the page state you
        # want without paging. Arrows stay conditional; the pending count
        # rides along when the spinner row itself is off-screen.
        _parts = [f"{_n_on} on", f"{_n_off} off", f"{_n_live} live"]
        if head:
            _parts.append(f"▲{len(head)}")
        if tail:
            _parts.append(f"▼{len(tail)}")
        if pending and _pend_idx is not None and not (
                self._top <= _pend_idx < self._top + h):
            _parts.append("⟳ swap running")
        page += (f"\n[{theme.DIM}]{' · '.join(_parts)} · "
                 f"PgUp/PgDn · Home/End[/{theme.DIM}]")
        self.update(page)

    def _tick_pending(self) -> None:
        if self._pending:  # keep elapsed-s / spinner alive while an action runs
            self._spinner += 1
            self._paint()
        else:
            # LIVE COLUMN: refresh /stats readouts every ~2s (the tick is
            # 0.4s). Repaint from the SAME rows — no /config, no systemctl,
            # no row-count change (selection can't jump under the arrow).
            self._tick_n = getattr(self, "_tick_n", 0) + 1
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
        self.app.call_from_thread(self._paint)

    def _move(self, d: int) -> None:
        with self._lock:
            n = len([1 for r in self._rows
                     if r[3] in ("toggle", "cycle", "action")])
        if not n:
            return
        self._sel = max(0, min(n - 1, self._sel + d))
        if self._rows:
            self._paint()  # instant, no reload

    def _page(self, d: int) -> None:
        try:
            n = max(6, self.parent.content_region.height - 6)
        except Exception:
            n = 24
        self._top = max(0, self._top + d * n)
        self._paint()

    def _act(self, kind_hint: str) -> None:
        with self._lock:
            rows = list(self._rows)
        if not rows:
            return
        selectable = [r for r in rows if r[3] in ("toggle", "cycle", "action")]
        if self._sel >= len(selectable):
            return
        _s, _l, _v, kind, key = selectable[self._sel]
        kind = kind if kind in ("toggle", "cycle") else kind_hint
        self._do_action(key)

    @work(thread=True, exclusive=True)
    def _do_action(self, key: str) -> None:
        import time as _t

        from . import settings
        # 2ND-VOICE CONFIRM (user policy 2026-09-23): the guard returns
        # '⚠ confirm|<ctx>' instead of enabling. First Enter arms (warning +
        # countdown shown in the ack); the NEXT Enter on the same row forces.
        force = getattr(self, "_confirm_key", "") == key and \
            _t.time() - getattr(self, "_confirm_t0", 0.0) < 20.0
        self._confirm_key = ""
        # LIVE FEEDBACK: row goes spinner+elapsed-s while the action runs.
        # For background switches (asr/llm device) a JOB WATCHER keeps the
        # progress alive — polling is-active every 2s until the unit is
        # genuinely 'active' (or 180s cap) — so the panel shows the real
        # swap progressing instead of a 1ms flash then a stale row.
        self._pending = key
        self._pending_t0 = _t.time()
        self.app.call_from_thread(self._paint)
        if force:
            settings._FORCED["key"] = key  # consumed once by run()
        ack = settings.run(key, app=self.app)  # blocking
        if isinstance(ack, str) and ack.startswith(settings.CONFIRM_2VOICE):
            ctx = ack.split("|", 1)[1] if "|" in ack else "?"
            self._confirm_key, self._confirm_t0 = key, _t.time()
            ack = (f"⚠ 2nd voice → KV ctx {ctx} floor + LLM restart. "
                   f"ENTER again within 20s to confirm · any other key cancels")
        # OWNERSHIP: on the watched path the WATCHER owns _pending (the
        # old code cleared it here, and that wipe beat the watcher's set
        # → progress died after ~1s, the "1ms flash" bug). While watching,
        # skip refresh_rows(): _reload is an exclusive worker that would
        # kill this one mid-watch.
        # Readiness = the service's OWN health endpoint, not systemctl
        # state (Type=simple units read 'active' the moment the process
        # spawns — the model is still loading for ~100s GPU / ~5s CPU).
        # Poll health until ok, painting live progress the whole way.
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
        self.app.call_from_thread(self._clear_pending, ack[:60])
        self.refresh_rows()

    def _watch_health(self, url: str, unit: str, target: str,
                      key: str) -> None:
        """Hold the row in live-progress until the engine's health
        endpoint answers ok — the REAL 'model loaded' signal (systemd
        'active' fires at process spawn, long before weights are up)."""
        import json as _json
        import time as _t
        import urllib.request as _ur
        self._pending = key
        self._pending_t0 = _t.time()
        from ..engine import clear_alert, set_alert
        who = key.split("_")[0]
        set_alert(who, target, "loading")
        deadline = _t.time() + 300
        while _t.time() < deadline:
            ok = False
            try:
                with _ur.urlopen(url, timeout=2) as r:
                    ok = _json.loads(r.read()).get("status") == "ok"
            except Exception:
                ok = False
            if ok:
                self._pending = None
                self.app.call_from_thread(self._settle_alert,
                                          f"{target} {who} ready ✓")
                return
            self._paint_async()
            _t.sleep(1)
        self._pending = None
        clear_alert()   # imported once at the top of this method
        self.app.call_from_thread(
            self._flash_and_paint,
            f"⏳ {target} still loading after 5min — check F3/F6")

    def _paint_async(self) -> None:
        with contextlib.suppress(Exception):
            self.app.call_from_thread(self._paint)

    def _settle_alert(self, ack: str) -> None:
        from ..engine import clear_alert
        clear_alert()
        self.app.flash(ack)
        self.refresh_rows()

    def _flash_and_paint(self, ack: str) -> None:
        self.app.flash(ack)
        self.refresh_rows()  # safe here: the watcher worker is finishing

    def _clear_pending(self, ack: str) -> None:
        self._pending = None
        self.app.flash(ack)
        self._paint()

    def on_key(self, event) -> None:
        if event.key != "enter":  # any other key disarms a pending 2-voice confirm
            self._confirm_key = ""
        kmap = {"up": lambda: self._move(-1), "down": lambda: self._move(1),
                "enter": lambda: self._act("toggle"),
                "tab": lambda: self._act("cycle"),
                "r": lambda: self.refresh_rows(),
                "pageup": lambda: self._page(-1),
                "pagedown": lambda: self._page(1),
                "home": lambda: setattr(self, "_top", 0) or self._paint(),
                "end": lambda: setattr(self, "_top", 9_999_999) or self._paint(),
                "escape": lambda: self.app.action_page("dash")}
        fn = kmap.get(event.key)
        if fn:
            fn()
            event.prevent_default()
