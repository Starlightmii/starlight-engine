"""F5 Settings — the live config registry, ported from v1 (voice_tui.py).

`actions()` is the single source of truth: the same (section, label, value,
kind, key) rows drive BOTH this screen and the Ctrl+P palette. Every value is
real (engine /config, systemd states, /tmp mode file); every action maps 1:1
to v1's do_palette_action handlers.
"""
# Textual 8.2.8's stubs type Widget.parent as a bare DOMNode and App without
# this app's own methods, so Pyright reports framework-typing
# artifacts here — content_region / flash / action_page. They
# are verified by the runtime gates (smoke 67 + pty 8 + snapshots) instead.
# pyright: reportAttributeAccessIssue=false, reportOptionalMemberAccess=false, reportMissingImports=false
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from textual import work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets import Input, Static, OptionList
from textual.widgets.option_list import Option
from rich.text import Text

from .. import cadence, theme
from ..store import STORE, alternate_route, service_port_state, service_ports
from ..theme import offline_line
from ..provider_settings import ProviderSettings, provider_values, valid_snapshot as valid_snapshot
from ...runtime_control import ControlError, post_config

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
    "tts_stream": True, "tts_stream_supported": True,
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


def _wake_words() -> dict:
    """The wake words she currently answers to (GET /stats, engine truth).

    Empty when the loop is offline — the row then shows the last known list
    from the store if it has one, else an em dash. Never invents defaults:
    the editable set lives on the engine side (wake_words.py)."""
    if _FROZEN:
        return {"moonlight": ["moonlight", "moon lite", "moon light"],
                "zero_two": ["zero two", "zero2", "002", "zero to",
                             "darling"]}
    try:
        with urllib.request.urlopen("http://127.0.0.1:8760/stats", timeout=3) as r:
            words = json.loads(r.read()).get("wake_words")
            if isinstance(words, dict):
                return words
    except Exception:
        pass
    try:
        from ..store import STORE
        words = (STORE.get("stats") or {}).get("wake_words")
        if isinstance(words, dict):
            return words
    except Exception:
        pass
    return {}


_POST_STATE = threading.local()


def _config_ack(payload: dict, result: dict) -> bool:
    """A successful HTTP status alone does not acknowledge a setting."""
    if not isinstance(result, dict) or result.get("ok") is False or result.get("error"):
        return False
    if result.get("status") not in (None, "ok") or result.get("errors") or result.get("persisted") is False:
        return False
    changed = result.get("changed")
    if not isinstance(changed, dict) or not changed:
        return False
    def leaves(value, prefix=""):
        out = {}
        for key, item in value.items():
            path = prefix + "." + key if prefix else key
            if isinstance(item, dict):
                out.update(leaves(item, path))
            else:
                out[path] = item
        return out
    actual = leaves(changed)
    if any(key.endswith("_error") for key in actual):
        return False
    aliases = {
        "asr_backend": "asr", "asr_service_http": "asr", "asr_service_ws": "asr",
        "asr_legacy_ws": "asr", "asr_vad_gate": "asr_stream", "asr_smart_endpoint": "asr_stream",
        "llm_router_url": "llm", "llm_local_url": "llm", "llm_cloud_model": "llm",
        "llm_local_model": "llm",
    }
    requested = leaves({key: value for key, value in payload.items() if key != "owner"})
    return bool(requested) and all(
        (key in actual and actual[key] == requested[key]) or (aliases.get(key) in changed and isinstance(changed[aliases[key]], dict)
                          and bool(changed[aliases[key]]))
        for key in requested)


def _post_failure() -> str:
    return "✗ " + getattr(_POST_STATE, "error", "Change not confirmed; refresh saved settings.")[:200]


def _post(path: str, payload: dict) -> bool:
    _POST_STATE.error = "Change not confirmed; refresh saved settings."
    try:
        if path == "/config":
            result = post_config(payload, timeout=30)
        else:
            req = urllib.request.Request(
                f"http://127.0.0.1:8760{path}",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as response:
                result = json.load(response)
        if path == "/config" and not _config_ack(payload, result):
            _POST_STATE.error = str(result.get("error") or "The engine did not acknowledge this setting.") if isinstance(result, dict) else "Invalid settings response."
            return False
        if not isinstance(result, dict) or result.get("ok") is False or result.get("error") or result.get("status") == "error":
            _POST_STATE.error = str(result.get("error") or "Action was not confirmed.") if isinstance(result, dict) else "Invalid action response."
            return False
        return True
    except ControlError as exc:
        _POST_STATE.error = str(exc)[:200]
        return False
    except urllib.error.HTTPError as exc:
        try:
            result = json.load(exc)
            _POST_STATE.error = str(result.get("error") or f"Request rejected (HTTP {exc.code}).")
        except (ValueError, AttributeError, OSError):
            _POST_STATE.error = f"Request rejected (HTTP {exc.code})."
        return False
    except Exception:
        _POST_STATE.error = "Request not confirmed. Refresh saved settings before retrying."
        return False


_PROVIDER_KEYS = {
    "llm_mode", "llm_router_url", "llm_local_url", "llm_cloud_model", "llm_local_model",
    "provider_effective", "provider_effective_model", "provider_cloud_state", "provider_local_state", "provider_key",
}


def provider_row_values(snapshot):
    values = provider_values(snapshot)
    config = snapshot.get("config", {}) if isinstance(snapshot, dict) else {}
    for row_key, config_key in (("llm_router_url", "router_url"), ("llm_local_url", "local_url"),
                                ("llm_cloud_model", "cloud_model"), ("llm_local_model", "local_model")):
        value = config.get(config_key)
        values[row_key] = value if isinstance(value, str) and value else "Unknown"
    values["llm_local_only"] = "on" if isinstance(snapshot, dict) and snapshot.get("mode") == "local" else "off"
    return values


def _vs() -> dict:
    """Voice enable-state from the selected TTS endpoint ({} offline)."""
    if _FROZEN:
        return {"qiqi": True, "zero_two": True}
    try:
        with urllib.request.urlopen(_tts_base() + "/voice-state", timeout=2) as x:
            return json.loads(x.read()).get("enabled") or {}
    except Exception:
        return {}


def _voice_post(path: str, who: str) -> bool:
    return bool(_tts(path, {"voice": who}))


def _voice_count_loaded() -> int:
    """Resident voice count from the selected TTS /health — 0 when offline.
    Distinct from _vs(): 'enabled' is intent, 'voices_loaded' is VRAM cost."""
    if _FROZEN:
        return 0
    try:
        with urllib.request.urlopen(_tts_base() + "/health", timeout=2) as x:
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
            kv = (STORE.get("stats") or {}).get("kv") or {}
            resident = int(kv.get("voices") or 0) or _voice_count_loaded()
        except Exception:
            resident = _voice_count_loaded()
        if resident >= 1:
            ctx = ((STORE.get("stats") or {}).get("kv") or {}).get("ctx_target")
            return f"{CONFIRM_2VOICE}|{ctx or 8192}"
    ok = _voice_post("/voice/enable" if on else "/voice/disable", who)
    return f"{who} {'on' if on else 'off'} ✓" if ok else "✗ tts offline"


def _tts(path: str, payload: dict, timeout: float = 5.0):
    """Selected TTS endpoint POST; explicit application failures are not success."""
    try:
        req = urllib.request.Request(
            _tts_base() + path,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            result = json.loads(r.read() or b"{}")
        if (not isinstance(result, dict) or result.get("error") or result.get("ok") is False
                or result.get("status") in ("error", "failed")):
            return None
        return result
    except Exception:
        return None


def _tts_config() -> dict:
    """{streaming_mode, is_half, auto_emotion, voices_loaded} ({} offline)."""
    if _FROZEN:
        return {"streaming_mode": True, "is_half": True,
                "auto_emotion": True, "voices_loaded": ["qiqi", "zero_two"]}
    try:
        with urllib.request.urlopen(_tts_base() + "/config",
                                    timeout=2) as x:
            return json.loads(x.read())
    except Exception:
        return {}


def _tts_ep() -> dict:
    """Effective TTS endpoint registry (``engines/voice/tts_endpoints.py``).

    Never raises: a broken import or state file must not take down F5 itself.
    """
    try:
        from ...tts_endpoints import get_tts_config
        return get_tts_config()
    except Exception:
        return {"backend": "gpt_sovits", "host": "127.0.0.1",
                "port": "9880",
                "base_url": "http://127.0.0.1:9880",
                "expected_port_for_backend": "9880",
                "port_matches_backend": True}


def _tts_base() -> str:
    """Use the same endpoint as the F5 selection and health readout."""
    base = str(_tts_ep().get("base_url") or "").rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise ValueError("Selected TTS endpoint is unavailable")
    return base


def _tts_health(base_url: str) -> dict:
    """GET {base_url}/health → dict, or {} when the backend is not answering.

    The URL is derived from the persisted endpoint registry, so restrict it to
    http/https — a state file must not be able to steer this at ``file:`` or a
    custom scheme (ruff S310).
    """
    if _FROZEN:
        return {"status": "ok", "voices_loaded": ["qiqi"],
                "voice_count": 1, "degraded": False, "vram_mb": 3000}
    url = f"{base_url}/health"
    if not url.startswith(("http://", "https://")):
        return {}
    try:
        with urllib.request.urlopen(url, timeout=2) as x:  # noqa: S310
            d = json.loads(x.read() or b"{}")
            return d if isinstance(d, dict) else {}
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


def _asr_service_engine() -> str:
    """Engine name from the :8780 readiness payload ("granite"/"parakeet"), or "".

    The managed starlight-asr unit is engine-agnostic at the systemd level;
    only its readiness payload says which recognizer is actually serving.
    Frozen/demo mode never probes the network.
    """
    if _FROZEN:
        return ""
    try:
        with urllib.request.urlopen("http://127.0.0.1:8780/health/ready", timeout=1) as x:  # noqa: S310
            d = json.loads(x.read() or b"{}")
        eng = str(d.get("engine") or "").strip().lower() if isinstance(d, dict) else ""
        return eng if eng in ("granite", "parakeet") else ""
    except Exception:
        return ""


def _asr_device_service_label() -> str:
    eng = _asr_service_engine()
    return "service" + (f" · {eng}" if eng else "") + " · " + ("up" if _svc("starlight-asr") else "off")


def _asr_ep() -> dict:
    """Effective ASR registry (``~/.local/state/.../asr_endpoints.json``).

    F5 fallback when the engine's /config is unreachable (voice loop
    off): the same state file live_asr and the F8 panel read, so the
    ASR rows show the persisted routing instead of a wall of "—".
    Never raises: a broken state file must not take down F5 itself.
    """
    if _FROZEN:
        return {}
    try:
        with open(os.path.expanduser(
                "~/.local/state/starlight/asr_endpoints.json")) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def model_choices(detected, current="auto"):
    """Exact advertised IDs, not shortened labels or invented models."""
    ids=detected.get("models")
    ids=ids if isinstance(ids,list) else []
    values=list(dict.fromkeys(["auto"]+[m for m in ids if isinstance(m,str) and m and m.isprintable()]))[:257]
    if isinstance(current,str) and current and current not in values and current.isprintable():
        values.append(current)
    return values

def local_model_values(detected):
    """Pure live row values shared by initial settings load and UI ticks."""
    state=detected.get("state")
    ready=state=="ready"
    name=detected.get("display_model") or detected.get("model")
    context=detected.get("context")
    native=detected.get("native_tools")
    return {
        "llm_detected_model": str(name) if ready and name else
            ("Detecting…" if state=="detecting" else "Unavailable" if state=="unavailable" else "Not verified"),
        "llm_detected_id": str(detected.get("model") or "—") if ready else "—",
        "llm_detected_context": f"{context:,} tokens" if ready and type(context) is int else "Unknown",
        "llm_trained_context": f"{detected['trained_context']:,} tokens" if ready and type(detected.get("trained_context")) is int else "Unknown",
        "llm_quantization": str(detected.get("quantization") or "Unknown") if ready else "Unknown",
        "llm_available_models": ", ".join(str(m) for m in detected.get("models",[])[:8]) or "—",
        "llm_discovery_state": ("Ready · native tools" if native is True else "Ready · no native tools" if native is False else "Ready · tools unverified") if ready else str(detected.get("error") or state or "Not verified")[:160],
    }

def _llm_ep() -> dict:
    """Effective LLM routing registry (``llm_endpoints.json``) — the
    offline fallback for the /config "llm" block (same rationale)."""
    if _FROZEN:
        return {}
    try:
        with open(os.path.expanduser(
                "~/.local/state/starlight/llm_endpoints.json")) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _mode() -> str:
    """Persisted LLM mode — the file realtime_voice.get_mode() reads
    (state dir: survives reboots; the old /tmp path was always empty).
    'omni' is the engine default, so a missing file must NOT read as
    'both' (that mislabelled the loop-off F5 rows)."""
    if _FROZEN:
        return "both"
    try:
        with open(os.path.expanduser(
                "~/.local/state/starlight/voice_mode")) as f:
            return f.read().strip() or "omni"
    except OSError:
        return "omni"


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
    """Format the existing sample. The budget planner probes real services."""
    gpu = s.get("gpu")
    if not isinstance(gpu, dict):
        return None
    used, total = gpu.get("vram_used_gb"), gpu.get("vram_total_gb")
    if (type(used) not in (int, float) or type(total) not in (int, float)
            or not 0 <= used <= total or not 0 < total < float("inf")
            or STORE.gpu_age(s) > 6):
        return None
    return f"{used:.1f}/{total:g} GiB"


def current_readings() -> dict:
    """A fresh copy of the shared store's readouts, with no service calls."""
    stats = STORE.get("stats")
    if isinstance(stats, dict) and STORE.get("core_up") is not False and STORE.sample_age("stats") <= 6:
        try:
            return _live_vals(stats)
        except (AttributeError, TypeError, ValueError, OverflowError):
            pass
    return _live_vals({})


def _live_vals(s: dict) -> dict:
    """Per-row LIVE readouts from one /stats payload ('—' when absent).

    The value column shows what /config says; this shows what the
    engine is DOING right now (wake score, VAD state, effective
    barge-in guard, live thresholds as the engine actually loaded
    them). Empty stats (engine offline) → every readout '—'.
    """
    def port(n: str) -> str | None:
        target = int(n)
        if alternate_route(s, target):
            return "custom route"
        return {"ok": "up", "warn": "still running", "standby": "standby",
                "down": "down"}.get(service_port_state(s, target))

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
        # :9880 = Moonlight TTS (voices + its config),
        # :8081 local LLM, :8780 service ASR / :8765 legacy admin probe
        # (KNOWN_PORTS map in main.py; backend picks which one).
        "voice_moonlight": port("9880"), "voice_zero_two": port("9880"),
        "vram": _vram_str(s),
        "tts_dtype": port("9880"),
        "tts_stream": port("9880"), "tts_voices": port("9880"),
        "tts_endpoint": port("9880"),
        "tts_health": port("9880"),
        "llm_device": port("8081"),
        "asr_device": port(str(service_ports(s)[0])),
        "llm_mode": s.get("llm_mode"),          # live mode vs /tmp file
        "wake": f2(max(scores.values())) if scores else None,
        # the live wake SCORE per persona — what she heard you at, right
        # now. The kit's F5 detail card shows it as the "live" row of a
        # threshold ("0.18 (you, now)"), next to default/current.
        "wake_score_moonlight": f2(scores.get("moonlight")),
        "wake_score_zero_two": f2(scores.get("zero_two")),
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
                             or (vad.get("source") if vad.get("loaded") else None)),
        # TTS backend readout for the live row.
        "tts_backend": port("9880"),
    }
    return {k: (x if x else "—") for k, x in v.items()}


_THEME_NOW = None


def _ui_theme(cur: str | None = None) -> str:
    """UI theme name for the registry row (`cur` records a change)."""
    if cur:
        global _THEME_NOW
        _THEME_NOW = theme.canonical(cur)
    if _THEME_NOW is None:
        from ..cockpit_themes import preferred
        return preferred()
    return _THEME_NOW


def actions(force: bool = False,
            overrides: dict | None = None) -> list[tuple[str, str, str, str, str]]:
    """(section, label, current value, kind, action key) — values are REAL.

    `overrides` pins individual values by key. The frozen golden's posed
    frame uses it (the F4 pattern): the ROWS stay code-owned, but the
    readings that come from the host — a config file, a live probe, the
    saved persona — are pinned, so the frame cannot drift when the
    machine does.
    """
    global _CACHE
    import time as _t
    if not force and _CACHE and _t.time() - _CACHE[0] < CACHE_TTL:
        return _CACHE[1]
    cfg = _get("/config") or {}
    provider_snapshot = _get("/providers") or {}
    provider_info = provider_row_values(provider_snapshot)
    wake = (cfg.get("wake") or {})
    thr = (wake.get("threshold") or {})
    wm = _f(thr.get("moonlight", 0.3), 0.3)
    wz = _f(thr.get("zero_two", 0.3), 0.3)
    vad = (cfg.get("vad") or {})
    bi = (cfg.get("barge_in") or {})
    try:
        stats = STORE.get("stats") or {}
    except Exception:
        stats = {}
    live = current_readings()
    # WAKE SWITCH v2 (2026-09-21): the switch reads the ENGINE's live
    # listen_all flag (POSTed to /stats echo), not a threshold heuristic.
    listen_all = bool(cfg.get("listen_all", False))
    mic_lbl = (stats.get("capture") or {}).get("device_label", "analog")
    vs = _vs()
    tc = _tts_config()
    _asr_raw = cfg.get("asr") or _asr_ep()   # /config, else the registry file
    asr = _asr_raw if isinstance(_asr_raw, dict) else {}
    # LLM ROUTING (2026-10-16): editable endpoint registry (llm_endpoints),
    # echoed by the engine's /config "llm" block; the file stands in when
    # the voice loop (and with it /config) is off.
    _llm_raw = cfg.get("llm") or _llm_ep()
    llm_ep = _llm_raw if isinstance(_llm_raw, dict) else {}
    detected = llm_ep.get("local_model_status") or {}
    model_values = local_model_values(detected)
    vg = (cfg.get("vad_gate") or {})
    # TTS routing (2026-10-16): backend/host/port registry + a live health
    # probe of the resolved base URL. TTS-only feature.
    tep = _tts_ep()
    _th = _tts_health(str(tep.get("base_url") or ""))
    if _th:
        try:
            _nvoices = int(_th.get("voice_count") or 0)
        except (TypeError, ValueError):
            _nvoices = 0
        tts_health_lbl = (f"{_th.get('status') or '?'} · {_nvoices} "
                          f"voice{'' if _nvoices == 1 else 's'}")
        if _th.get("degraded"):
            tts_health_lbl += " · degraded"
    else:
        tts_health_lbl = "offline"
    if not tep.get("port_matches_backend"):
        _exp = tep.get("expected_port_for_backend")
        tts_health_lbl += f" · port≠{_exp}"
    from ...desktop.access import MODES, mode as desktop_access_mode
    rows = [
        ("ACCESS", "Approval mode", MODES[desktop_access_mode()], "edit", "desktop_access"),
        ("VOICE", "GPU memory", live["vram"], "live", "vram"),
        ("VOICE", "Speak · Moonlight",
         "on" if vs.get("moonlight", vs.get("qiqi", True)) else "off",
         "toggle", "voice_moonlight"),
        ("VOICE", "Speak · Zero Two",
         "on" if vs.get("zero_two", True) else "off",
         "toggle", "voice_zero_two"),
        # 'Speak · mi' REMOVED (2026-10-17): the mi persona is Pocket-only
        # (voices.yaml: pocket builtin "anna"). The hu_tao checkpoint belongs
        # to zero_two, and the old GPT-SoVITS server carried a guard so that
        # voice="mi" could never speak it. Exposing a toggle for it here only
        # ever produced the wrong voice.
        #
        # fp16 / streaming are NOT switches on this engine: dtype is fixed at
        # model load and GSV-TTS-Lite always streams chunks. Shown read-only so
        # the screen can't claim a change that did not happen.
        ("VOICE", "TTS precision",
         str(tc.get("dtype") or ("fp16" if tc.get("is_half") else "fp32")),
         "live", "tts_dtype"),
        ("VOICE", "TTS streaming",
         "native" if tc.get("streaming_mode") else "sentence chunks",
         "live", "tts_stream"),
        *[("VOICE", f"Pace · {label}", str(((tc.get("behavior") or {}).get("defaults") or {}).get(who,{}).get("delivery","unavailable")),
           "cycle" if who in ((tc.get("behavior") or {}).get("defaults") or {}) else "live", "pace_"+who)
          for who,label in (("moonlight","Moonlight"),("zero_two","Zero Two"))],
        *[("VOICE", f"Emotion · {label}", str(((tc.get("behavior") or {}).get("defaults") or {}).get(who,{}).get("emotion","unavailable")),
           "cycle" if who in ((tc.get("behavior") or {}).get("defaults") or {}) else "live", "emotion_"+who)
          for who,label in (("moonlight","Moonlight"),("zero_two","Zero Two"))],
        # WAKE SWITCH v2 (2026-09-21, regenerated row per user spec):
        # ON = wake-gated (only wake words respond, rest ignored);
        # OFF = listen-all (every word answered in realtime). Replaces the
        # old "wake_enabled" toggle whose OFF state just deafened her.
        ("VOICE", "Wake switch (gated ↔ listen-all)",
         "listen-all" if listen_all else "gated", "toggle", "wake"),
        ("VOICE", "Wake sensitivity",
         "high" if wm <= 0.22 else ("normal" if wm <= 0.3 else "off"),
         "cycle", "wake_sens"),
        ("VOICE", "Wake threshold · moonlight", f"{wm:.2f}", "cycle", "wake_moon"),
        # WAKE WORDS (2026-10-17): the gate is the ASR TRANSCRIPT, so the
        # words she answers to are editable data — one row per persona,
        # Enter opens the editor modal. The thresholds above still matter:
        # they drive the ONNX models' F1 meters + persona prior.
        ("VOICE", "Wake words · moonlight",
         ", ".join(_wake_words().get("moonlight", [])) or "—",
         "edit", "wake_words_ml"),
        ("VOICE", "Wake words · zero two",
         ", ".join(_wake_words().get("zero_two", [])) or "—",
         "edit", "wake_words_zt"),
        ("VOICE", "Wake threshold · zero_two", f"{wz:.2f}", "cycle", "wake_zt"),
        ("VOICE", "Semantic VAD",
         "on" if vad.get("semantic_enabled", True) else "off", "toggle",
         "semantic"),
        ("VOICE", "End-of-turn silence",
         f"{_f(vad.get('silence_threshold', 0.9), 0.9):.1f}s", "cycle",
         "vad_sil"),
        # VAD TUNING (2026-10-16): the two engine-accepted knobs that had no
        # row. speech_confidence, not gate threshold: the confidence VAD
        # needs to call a frame speech (energy path); gate threshold is the
        # FireRed Stream-VAD prob (below, near VAD backend).
        ("VOICE", "VAD speech confidence",
         f"{_f(vad.get('speech_confidence', 0.5), 0.5):.2f}", "cycle",
         "vad_conf"),
        ("VOICE", "Barge-in RMS",
         f"{_f(bi.get('rms_threshold', 0.06), 0.06):.2f}", "cycle", "bi_rms"),
        ("VOICE", "Backchannels",
         "on" if (cfg.get("backchannel") or {}).get("enabled", True) else "off",
         "toggle", "backchannel"),
        # AUDIO (kit order: the device first, then what is done to it)
        ("AUDIO", "Input device", mic_lbl, "cycle", "mic"),
        # the first-run wizard (kit r3-02) — the door for anyone who
        # skipped it on the first launch, and for a quick re-configure
        ("AUDIO", "Setup wizard", "→", "action", "setup_wizard"),
        ("AUDIO", "Echo cancel",
         "on" if (cfg.get("aec") or {}).get("enabled", True) else "off",
         "toggle", "aec"),
        # F5 switches (2026-09-11)
        ("VOICE", "Assistant (voice loop)",
         "on" if cfg.get("voice_loop", True) else "off", "toggle", "voice_loop"),
        ("VOICE", "VAD (speech detect)",
         "on" if vad.get("enabled", True) else "off", "toggle", "vad_on"),
        # read-only live readout — run() no-ops on it (backend is
        # engine-boot-selected; see _live_vals vad_gate_backend)
        ("VOICE", "VAD backend", str(vg.get("backend") or live.get("vad_gate_backend", "—")),
         "live", "vad_gate_backend"),
        # VAD TUNING (2026-10-16): the FireRed/omnivad speech threshold is
        # live-tunable on the running engine (no restart) — expose it.
        ("VOICE", "VAD gate threshold",
         f"{_f(vg.get('speech_on', 0.5), 0.5):.2f}", "cycle", "vad_gate_thr"),
        ("VOICE", "LLM output delivery",
         "final boundary" if llm_ep.get("agent_mode")=="universal" else "on" if cfg.get("llm_stream", True) else "off",
         "live" if llm_ep.get("agent_mode")=="universal" else "toggle", "llm_stream"),
        # F5 switches (2026-09-13): local-LLM chain-of-thought + realtime
        # streaming TTS + instant regex replies.
        ("VOICE", "LLM reasoning (thinking)",
         "on" if cfg.get("llm_reasoning", False) else "off", "toggle",
         "llm_reasoning"),
        # 'TTS engine · personas' (key tts_engine) REMOVED (2026-10-17):
        # it POSTed /config to :8760 (the voice loop) to flip between
        # "sovits" and "pocket". That loop is stopped, so the row always read
        # a stale value and its dispatch always answered _post_failure() —
        # and it duplicated the TTS backend row below, which is backed by a
        # real registry and a live health probe.
        # Provider settings come from the saved next-turn route. Runtime
        # observations and explicit connection tests are separate facts.
        ("VOICE", "Requested model mode",
         provider_info["llm_mode"], "edit", "llm_mode"),
        ("VOICE", "Effective route · next turn",
         provider_info["provider_effective"], "live", "provider_effective"),
        ("VOICE", "Configured model · next turn",
         provider_info["provider_effective_model"], "live", "provider_effective_model"),
        ("VOICE", "Cloud connection · test",
         provider_info["provider_cloud_state"], "edit", "provider_cloud_state"),
        ("VOICE", "Local connection · test",
         provider_info["provider_local_state"], "edit", "provider_local_state"),
        # LLM ROUTING (2026-10-16): editable endpoints + cloud model id,
        # echoing the ASR URL rows. Persisted in
        # ~/.local/state/starlight/llm_endpoints.json; the voice loop reads
        # the registry per call, so the next turn uses the new value.
        ("VOICE", "Cloud API base URL",
         provider_info["llm_router_url"], "edit", "llm_router_url"),
        ("VOICE", "Local API base URL",
         provider_info["llm_local_url"], "edit", "llm_local_url"),
        ("VOICE", "Cloud model name",
         provider_info["llm_cloud_model"], "edit", "llm_cloud_model"),
        ("VOICE", "Local model selection",
         provider_info["llm_local_model"], "edit", "llm_local_model"),
        ("VOICE", "Detected local model",
         model_values["llm_detected_model"], "live", "llm_detected_model"),
        ("VOICE", "Detected API model ID",
         model_values["llm_detected_id"], "live", "llm_detected_id"),
        ("VOICE", "Local context window",
         model_values["llm_detected_context"], "live", "llm_detected_context"),
        ("VOICE", "Model training context",
         model_values["llm_trained_context"], "live", "llm_trained_context"),
        ("VOICE", "Local quantization",
         model_values["llm_quantization"], "live", "llm_quantization"),
        ("VOICE", "Advertised model IDs",
         model_values["llm_available_models"], "live", "llm_available_models"),
        ("VOICE", "Local model connection",
         model_values["llm_discovery_state"], "live", "llm_discovery_state"),
        ("VOICE", "Agent runtime",
         str(llm_ep.get("agent_mode") or "—"), "live", "agent_runtime"),
        ("VOICE", "Cloud API key",
         provider_info["provider_key"], "edit", "provider_key"),
        ("VOICE", "TTS streaming (engine :8760)",
         ("on" if cfg.get("tts_stream") else "off") if cfg.get("tts_stream_supported") is True
         else "Unsupported by selected backend" if cfg.get("tts_stream_supported") is False
         else "Capability not reported",
         "toggle" if cfg.get("tts_stream_supported") is True else "live", "tts_streaming"),
        ("VOICE", "Chat audio replies",
         "on" if cfg.get("chat_speak", True) else "off", "toggle", "chat_speak"),
        ("VOICE", "Predictions (proactive)",
         "Legacy runtime only" if llm_ep.get("agent_mode") == "universal" else "on" if cfg.get("predict", True) else "off",
         "live" if llm_ep.get("agent_mode") == "universal" else "toggle", "predict"),
        ("VOICE", "Clap activation",
         "on" if (cfg.get("clap") or {}).get("enabled", True) else "off",
         "toggle", "clap"),
        ("VOICE", "Heartbeat (idle check-in)",
         "on" if (cfg.get("heartbeat") or {}).get("enabled", False) else "off",
         "toggle", "heartbeat"),
        ("VOICE", "Speaker verification",
         "on" if (cfg.get("verify") or {}).get("enabled", False) else "off",
         "toggle", "verify_on"),
        ("VOICE", "Fast replies (no LLM)",
         "Legacy runtime only" if llm_ep.get("agent_mode") == "universal" else "on" if cfg.get("fast_reply", True) else "off",
         "live" if llm_ep.get("agent_mode") == "universal" else "toggle", "fast_reply"),
        # DUPLICATE ROW FIX (2026-09-21, audit item 1): this row used to
        # display the stale /tmp/starlight_voice_mode file while posting to
        # the engine — two rows, one setting, guaranteed disagreement. The
        # VOICE "LLM model" row (same action key) is the single source of
        # truth now; PIPELINE keeps the mode TOGGLE (local-only ↔ both).
        ("PIPELINE", "Local model only",
         provider_info.get("llm_local_only", "Unknown"),
         "toggle", "llm_local_only"),
        # ASR DEVICE (2026-10-16): the service backend is the
        # watchdog-critical :8780 unit (one GPU variant, no cpu/off) — show
        # it live. The gpu/cpu/off cycle manages the legacy parakeet units
        # only and stays on the row when the backend is "legacy".
        ("PIPELINE", "ASR device",
         (_asr_device_service_label()
          if str(asr.get("backend") or "service").lower() == "service"
          else _dev("parakeet-asr", "parakeet-cpu")),
         ("live" if str(asr.get("backend") or "service").lower() == "service"
          else "cycle"),
         "asr_device"),
        ("PIPELINE", "Live captions",
         "on" if cfg.get("asr_streaming", True) else "off",
         "toggle", "asr_stream"),
        # LIVE-ASR STREAM SWITCHES (2026-10-16): engine-side service_asr
        # runtime gate — unlike the client-side asr_streaming row above.
        ("PIPELINE", "ASR VAD gate",
         "on" if cfg.get("asr_vad_gate", True) else "off",
         "toggle", "asr_vad_gate"),
        ("PIPELINE", "ASR smart endpoint",
         "on" if cfg.get("asr_smart_endpoint", False) else "off",
         "toggle", "asr_smart_endpoint"),
        # ASR ROUTING (2026-10-16): backend + editable endpoints, live from
        # the engine's /config (live_asr effective registry). Persisted in
        # ~/.local/state/starlight/asr_endpoints.json; next turn reconnects.
        ("PIPELINE", "Backend",
         str(asr.get("backend") or "—"), "cycle", "asr_backend"),
        ("PIPELINE", "ASR service URL",
         str(asr.get("service_http") or "—"), "edit", "asr_service_url"),
        ("PIPELINE", "ASR legacy URL",
         str(asr.get("legacy_ws") or "—"), "edit", "asr_legacy_ws"),
        ("PIPELINE", "LLM device",
         _dev("starlight-llm", "starlight-llm-cpu"), "cycle",
         "llm_device"),
        # TTS ROUTING (2026-10-16): backend + editable endpoint, mirroring
        # the ASR rows above. Live health is probed from the resolved base
        # URL; selection is persisted in
        # ~/.local/state/starlight/tts_endpoints.json. TTS-only — the ASR and
        # LLM rows are untouched.
        ("PIPELINE", "TTS backend",
         str(tep.get("backend") or "—"), "cycle", "tts_backend"),
        ("PIPELINE", "TTS API endpoint",
         str(tep.get("base_url") or "—"), "edit", "tts_endpoint"),
        ("PIPELINE", "TTS API health",
         tts_health_lbl, "live", "tts_health"),
        ("PIPELINE", "TTS engine alive",
         "on" if _th else "off",
         "live", "tts_alive"),
        # Pocket workers row REMOVED (2026-10-17): pocket-tts was retired from
        # this project once GSV-TTS-Lite replaced it as the only TTS engine.
        ("TEST", "Fire wake · moonlight", "→", "action", "test_moon"),
        ("TEST", "Fire wake · zero_two", "→", "action", "test_zt"),
        ("TEST", "Speak test (Moonlight)", "→", "action", "speak_test"),
        ("TEST", "Hush TTS (barge)", "→", "action", "tts_hush"),
        ("TEST", "Preload voices VRAM", "→", "action", "tts_preload"),
        ("TEST", "Replay last wake (replay)", "→", "action", "wake_replay"),
        ("UI", "Refresh interval", f"{_cadence_ms()}ms", "cycle", "refresh"),
        ("UI", "Theme", _ui_theme(), "cycle", "ui_theme"),
    ]
    if overrides:
        rows = [(sec, lbl, val if (key in _PROVIDER_KEYS or key == "llm_local_only") and not _FROZEN else overrides.get(key, val), kind, key)
                for sec, lbl, val, kind, key in rows]
    _CACHE = (_t.time(), rows)
    _LIVE.clear()
    _LIVE.update(live)
    _LIVE.pop("llm_mode", None)  # Saved next-turn routing is distinct from a runtime observation.
    return rows


def _settings_refresh(app) -> None:
    with contextlib.suppress(Exception):
        app.screen_stack[0].query_one("#page-settings").refresh_rows()


def _edit_asr_endpoint(key: str, cur: str, app=None) -> str:
    """F5 edit row → text modal → POST derived endpoint fields to :8760."""
    if app is None:
        return "✗ open Settings (F5) to edit the endpoint"
    from ...live_asr import normalize_asr_url
    which = "service" if key == "asr_service_url" else "legacy"
    label = {"service": "ASR service URL", "legacy": "ASR legacy URL"}[which]
    hint = ("http://host:port (ws target derived) · or a full ws:// URL"
            if which == "service" else "ws://host:port/ws (legacy parakeet)")

    def done(result) -> None:
        if not result:
            return

        def apply() -> None:
            try:
                fields = normalize_asr_url(which, result)
            except ValueError as e:
                app.call_from_thread(app.flash, f"✗ {e}"[:70])
                return
            ok = _post("/config", fields)
            shown = fields.get("service_http") or fields.get("legacy_ws")
            app.call_from_thread(
                app.flash, (f"{label} → {shown} ✓" if ok
                            else _post_failure())[:70])
            if ok:
                app.call_from_thread(_settings_refresh, app)

        import threading as _th
        _th.Thread(target=apply, daemon=True).start()

    try:
        app.call_from_thread(app.push_screen,
                             AsrEditScreen(label, cur, hint), done)
    except Exception:
        return _post_failure()
    return f"editing {label.lower()}..."


def _edit_llm_endpoint(key: str, cur: str, app=None) -> str:
    """F5 edit row → text modal → POST llm endpoint fields to :8760.

    The engine persists them via the llm_endpoints registry and the voice
    loop reads it per call — the next turn already uses the new value.
    """
    if app is None:
        return "✗ open Settings (F5) to edit the endpoint"
    label = {"llm_router_url": "LLM router URL",
             "llm_local_url": "LLM local URL",
             "llm_cloud_model": "Cloud model name", "llm_local_model": "Local model selection"}[key]
    hint = ("auto (recommended), or exact ID for a multi-model server"
            if key=="llm_local_model" else "Exact cloud API model ID"
            if key=="llm_cloud_model" else "http://127.0.0.1:8081/v1 (OpenAI-compatible base)")

    def done(result) -> None:
        if not result:
            return
        v = str(result).strip()
        if not v:
            app.call_from_thread(app.flash, "✗ empty value")
            return
        if key not in ("llm_cloud_model","llm_local_model") and not v.startswith(("http://", "https://")):
            app.call_from_thread(app.flash, "✗ must start with http:// or https://")
            return

        def apply() -> None:
            ok = _post("/config", {key: v})
            app.call_from_thread(
                app.flash, (f"{label} → {v} ✓" if ok
                            else _post_failure())[:70])
            if ok:
                app.call_from_thread(_settings_refresh, app)

        import threading as _th
        _th.Thread(target=apply, daemon=True).start()

    try:
        # This action runs in the settings worker. Fetch the current
        # registry before opening the chooser, so an immediate URL edit
        # cannot leave us picking IDs from the old endpoint's stats.
        local={}
        if key=="llm_local_model":
            llm=(_get("/config") or {}).get("llm") or {}
            local=llm.get("local_model_status") or {}
            cur=str(llm.get("local_model") or cur)
        if local.get("models") and local.get("state") in ("ready","unavailable"):
            screen=LocalModelPicker(local,cur)
        else:
            screen=AsrEditScreen(label,cur,hint)
        app.call_from_thread(app.push_screen,screen,done)
    except Exception:
        return _post_failure()
    return f"editing {label.lower()}..."


def _edit_wake_words(key: str, cur: str, app=None) -> str:
    """F5 wake-word edit row → text modal → POST /config wake_words.

    The gate is the ASR transcript (engines/voice/wake_words.py), so the
    words are data: rename her here and the very next utterance uses it.
    Comma-separated; the engine persists to
    ~/.local/state/starlight/wake_words.json and rejects an empty list.
    """
    if app is None:
        return "✗ open Settings (F5) to edit the wake words"
    persona = "moonlight" if key == "wake_words_ml" else "zero_two"
    words = _wake_words().get(persona) or [w.strip() for w in cur.split(",")
                                          if w.strip()]

    def done(result) -> None:
        if not result:
            return
        # WakeWordScreen dismisses with (persona, words); a bare string is
        # tolerated so the same callback works from a plain text screen.
        if isinstance(result, tuple):
            persona, words = result
            picked = [str(w).strip().lower() for w in words if str(w).strip()]
        else:
            persona = "moonlight" if key == "wake_words_ml" else "zero_two"
            picked = [w.strip().lower() for w in str(result).split(",")
                      if w.strip()]
        if not picked:
            app.call_from_thread(app.flash, "✗ at least one word is required")
            return

        def apply() -> None:
            ok = _post("/config", {"wake_words": {persona: picked}})
            app.call_from_thread(
                app.flash,
                (f"{persona} → {', '.join(picked)} ✓" if ok
                 else "✗ engine offline (bad words?)")[:70])
            if ok:
                app.call_from_thread(_settings_refresh, app)

        import threading as _th
        _th.Thread(target=apply, daemon=True).start()

    try:
        # Normally run() executes on the action worker, so the push must be
        # marshalled to the UI thread. When it is already ON the UI thread
        # (keyboard-driven path, tests) call_from_thread raises — push
        # directly instead of reporting "engine offline".
        try:
            app.call_from_thread(app.push_screen,
                                 WakeWordScreen(persona, words), done)
        except Exception:
            app.push_screen(WakeWordScreen(persona, words), done)
    except Exception:
        return _post_failure()
    return f"editing {persona} wake words..."


def _edit_tts_endpoint(key: str, cur: str, app=None) -> str:
    """F5 TTS endpoint edit row → text modal → persist host+port.

    Mirrors ``_edit_asr_endpoint``. Accepts a full ``http://host:port`` URL (or
    a bare ``host:port``) and stores host/port into the TTS endpoint registry.
    There is no service POST: the endpoint is a client-side routing fact, and
    the engine keeps listening where it always did.
    """
    if app is None:
        return "✗ open Settings (F5) to edit the endpoint"
    label = "TTS API endpoint"
    hint = "http://host:port (default http://127.0.0.1:9880)"

    def done(result) -> None:
        if not result:
            return

        def apply() -> None:
            raw = str(result).strip()
            if "://" in raw:
                raw = raw.split("://", 1)[1]
            raw = raw.split("/", 1)[0]          # drop any path
            host, _, port = raw.partition(":")
            try:
                from ...tts_endpoints import set_tts_config
                eff = set_tts_config(host=host or None, port=port or None)
            except ValueError as e:
                app.call_from_thread(app.flash, f"✗ {e}"[:70])
                return
            except Exception as e:  # noqa: BLE001 - surface, never crash
                app.call_from_thread(
                    app.flash, f"✗ {type(e).__name__}: {e}"[:70])
                return
            app.call_from_thread(
                app.flash, f"{label} → {eff.get('base_url')} ✓"[:70])
            app.call_from_thread(_settings_refresh, app)

        import threading as _th
        _th.Thread(target=apply, daemon=True).start()

    try:
        app.call_from_thread(app.push_screen,
                             AsrEditScreen(label, cur, hint), done)
    except Exception:
        return _post_failure()
    return f"editing {label.lower()}..."


def run(key: str, app=None) -> str:
    """Execute a registry action → ack line (v1 do_palette_action parity).

    `app` optional: only the refresh action needs it (cadence reschedule).
    """
    _POST_STATE.error = "Change not confirmed; refresh saved settings."
    items = {k: (val, kind)
             for _sec, _lbl, val, kind, k in actions(force=True)}
    item = items.get(key)
    if not item:
        return f"✗ unknown action {key}"
    val, kind = item
    if kind == "live":  # read-only telemetry row — nothing to run
        return f"{key}: {val} (read-only)"

    if key.startswith(("pace_","emotion_")):
        kind,voice=key.split("_",1)
        field="delivery" if kind=="pace" else "emotion"
        options=("conversational","measured","soft","brisk") if kind=="pace" else ("auto","neutral","warm","happy","playful","curious","concerned","serious","excited")
        if val not in options:return "Behavior capability unavailable"
        nxt=options[(options.index(val)+1)%len(options)]
        result=_tts("/behavior",{"voice":voice,field:nxt})
        if not result or (result.get("current") or {}).get(field)!=nxt:return "Behavior change not confirmed"
        return f"{voice} {field} → {nxt} ✓ (runtime)"
    if key == "desktop_access":
        if app is None:
            return "Open F5 Approval mode to choose Ask or Full system access."
        from ..approval_settings import ApprovalSettings
        def done(_result):
            _settings_refresh(app)
        try:
            app.call_from_thread(app.push_screen, ApprovalSettings(), done)
        except RuntimeError:
            app.push_screen(ApprovalSettings(), done)
        return "Choose Ask or Full system access."

    if key in _PROVIDER_KEYS:
        if app is None:
            return "Open F5 model settings to choose the provider, model, credentials and connection test."
        target = "local" if key in ("llm_local_url", "llm_local_model", "provider_local_state") else "cloud"
        def done(_result):
            _settings_refresh(app)
        try:
            app.call_from_thread(app.push_screen, ProviderSettings(provider=target), done)
        except RuntimeError:
            app.push_screen(ProviderSettings(provider=target), done)
        return "Edit saved model settings; Save and Test are separate actions."

    def cyc(cur, lo, hi, step):
        v = _f(cur, lo) + step
        return round(lo, 2) if v > hi else round(v, 2)

    if key in ("voice_moonlight", "voice_zero_two"):
        who = {"voice_moonlight": "moonlight",
               "voice_zero_two": "zero_two"}[key]
        on = val != "on"
        force = _FORCED["key"] == key
        _FORCED["key"] = ""
        return _voice_toggle(who, on, force=force)
    # 'emotion' and 'tts_half' handlers REMOVED (2026-10-17): neither is a real
    # capability of the Lite engine. CosyVoice emotion tags are not part of
    # this backend, and dtype is fixed at model load (see _STATE['dtype']).
    # Their rows are now read-only ('live'), so a toggle path must not exist.
    if key == "wake":
        # WAKE SWITCH v2 (2026-09-21): val is the current MODE string —
        # "gated" or "listen-all". Toggle flips the semantics, not the
        # wake threshold. Post the NEXT state (this is exactly the class
        # of bug the old tts_engine ternary had — post the NEXT value).
        going_listen_all = val != "listen-all"
        return (f"wake switch → {'listen-all' if going_listen_all else 'gated'} ✓"
                if _post("/config", {"listen_all": going_listen_all})
                else _post_failure())
    if key in ("wake_moon", "wake_zt"):
        who = "moonlight" if key == "wake_moon" else "zero_two"
        v = (cyc(val, 0.10, 0.90, 0.05) if kind == "cycle"
             else round(_f(val, 0.30), 2))
        return f"{who} thr {v:.2f} ✓" if _post(
            "/config", {"wake": {"threshold": {who: v}}}) else _post_failure()
    if key == "wake_sens":
        nxt, m, z = PRESETS.get(val, ("high", 0.22, 0.10))
        return (f"wake sensitivity → {nxt} (m {m}/zt {z}) ✓" if _post(
            "/config", {"wake": {"threshold": {"moonlight": m,
                                               "zero_two": z}}})
                else _post_failure())
    if key == "semantic":
        on = val != "on"
        return f"semantic vad {'on' if on else 'off'} ✓" if _post(
            "/config", {"vad": {"semantic_enabled": on}}) else _post_failure()
    if key == "vad_sil":
        v = cyc(val.rstrip("s"), 0.3, 3.0, 0.1)
        return f"vad silence {v:.1f}s ✓" if _post(
            "/config", {"vad": {"silence_threshold": v}}) else _post_failure()
    if key == "vad_conf":
        v = cyc(val, 0.10, 0.90, 0.05)
        return f"vad confidence {v:.2f} ✓" if _post(
            "/config", {"vad": {"speech_confidence": v}}) else _post_failure()
    if key == "vad_gate_thr":
        v = cyc(val, 0.30, 0.90, 0.05)
        return f"vad gate thr {v:.2f} ✓" if _post(
            "/config", {"vad_gate": {"speech_on": v}}) else _post_failure()
    if key == "bi_rms":
        v = cyc(val, 0.02, 0.20, 0.01)
        return f"barge-in rms {v:.2f} ✓" if _post(
            "/config", {"barge_in": {"rms_threshold": v}}) else _post_failure()
    if key == "backchannel":
        on = val != "on"
        return f"backchannels {'on' if on else 'off'} ✓" if _post(
            "/config", {"backchannel": {"enabled": on}}) else _post_failure()
    if key == "aec":
        on = val != "on"
        return f"aec {'on' if on else 'off'} ✓" if _post(
            "/config", {"aec": {"enabled": on}}) else _post_failure()
    # F5 switches (2026-09-11)
    if key == "voice_loop":
        on = val != "on"
        return f"assistant {'on' if on else 'off'} ✓" if _post(
            "/config", {"voice_loop": on}) else _post_failure()
    if key == "vad_on":
        on = val != "on"
        return f"VAD {'on' if on else 'off'} ✓" if _post(
            "/config", {"vad": {"enabled": on}}) else _post_failure()
    if key == "llm_stream":
        on = val != "on"
        return f"streaming {'on' if on else 'off'} ✓" if _post(
            "/config", {"llm_stream": on}) else _post_failure()
    if key == "chat_speak":
        on = val != "on"
        return f"chat audio {'on' if on else 'off'} ✓" if _post(
            "/config", {"chat_speak": on}) else _post_failure()
    if key == "predict":
        on = val != "on"
        return f"predictions {'on' if on else 'off'} ✓" if _post(
            "/config", {"predict": on}) else _post_failure()
    if key == "llm_reasoning":
        on = val != "on"
        return f"thinking {'on' if on else 'off'} ✓" if _post(
            "/config", {"llm_reasoning": on}) else _post_failure()
    if key == "tts_streaming":
        # row value + this toggle both read/write the ENGINE's tts_stream
        # (:8760/config) — was a read(:9880 streaming_mode)/write(:8760
        # tts_stream) mismatch, the same disease as the dead engine switch
        on = val != "on"
        return f"tts streaming {'on' if on else 'off'} ✓" if _post(
            "/config", {"tts_stream": on}) else _post_failure()
    if key == "llm_local_only":
        # DUPLICATE ROW FIX: single PIPELINE toggle for local-only vs both;
        # full omni/local/both selection stays on the VOICE LLM-model row
        nxt = "local" if val != "on" else "both"
        return f"llm local-only {'on' if nxt == 'local' else 'off'} ✓" if _post(
            "/config", {"llm_mode": nxt}) else _post_failure()
    if key == "clap":
        on = val != "on"
        return f"clap {'on' if on else 'off'} ✓" if _post(
            "/config", {"clap": {"enabled": on}}) else _post_failure()
    if key == "heartbeat":
        on = val != "on"
        return f"heartbeat {'on' if on else 'off'} ✓" if _post(
            "/config", {"heartbeat": {"enabled": on}}) else _post_failure()
    if key == "verify_on":
        on = val != "on"
        r = _post("/config", {"verify": {"enabled": on}})
        return f"verify {'on' if on else 'off'} ✓" if r else _post_failure()
    if key == "fast_reply":
        on = val != "on"
        return f"fast replies {'on' if on else 'off'} ✓" if _post(
            "/config", {"fast_reply": on}) else _post_failure()
    if key == "asr_stream":
        # ASR STREAMING GATE (2026-10-16): was a POST to the legacy :8766
        # admin — dead with the service backend. Now a client-side engine
        # flag (works for both backends): on = live partials, off = batch
        # transcribe the buffered audio on silence.
        on = val != "on"
        return f"ASR streaming {'on' if on else 'off'} ✓" if _post(
            "/config", {"asr_streaming": on}) else _post_failure()
    if key == "asr_vad_gate":
        # Service-side gate: audio reaches :8780 only while FireRedVAD says
        # speech (GPU idles in room tone). Read per turn by service_asr.
        on = val != "on"
        return f"ASR VAD gate {'on' if on else 'off'} ✓" if _post(
            "/config", {"asr_vad_gate": on}) else _post_failure()
    if key == "asr_smart_endpoint":
        # 250 ms commit after terminal punctuation — service_asr checks the
        # live partial at every silence tick.
        on = val != "on"
        return f"ASR smart endpoint {'on' if on else 'off'} ✓" if _post(
            "/config", {"asr_smart_endpoint": on}) else _post_failure()
    if key == "asr_backend":
        nxt = "legacy" if str(val).strip().lower() == "service" else "service"
        if not _post("/config", {"asr_backend": nxt}):
            return _post_failure()
        note = (" (legacy :8765 must be running)" if nxt == "legacy" else "")
        return f"asr backend → {nxt} ✓{note}"
    if key in ("asr_service_url", "asr_legacy_ws"):
        return _edit_asr_endpoint(key, val, app)
    # WAKE WORDS (2026-10-17): the ASR-transcript gate is user-editable.
    if key in ("wake_words_ml", "wake_words_zt"):
        return _edit_wake_words(key, val, app)
    # ---------------------------------------------------------------- TTS
    # TTS ROUTING (2026-10-16). Selection only: these handlers never start or
    # stop a service, so a mis-click cannot cost you the known-good engine.
    if key == "tts_backend":
        # Single source of truth: tts_endpoints.BACKENDS. Hardcoding the order
        # here duplicated it and drifted (default became gsv_lite, cycle still
        # started at gpt_sovits).
        order: list[str]
        try:
            from ...tts_endpoints import BACKENDS as _BACKENDS
            order = [str(b) for b in _BACKENDS]
        except Exception:  # noqa: BLE001 - never break F5 over an import
            order = ["gsv_lite", "gpt_sovits"]
        cur = str(val).strip().lower()
        nxt = (order[(order.index(cur) + 1) % len(order)] if cur in order
               else order[0])
        try:
            from ...tts_endpoints import set_tts_config
            eff = set_tts_config(backend=nxt)
        except Exception as e:  # noqa: BLE001 - surface, never crash F5
            return f"✗ {type(e).__name__}: {e}"[:70]
        return f"tts backend → {nxt} ✓ (select only · port {eff.get('port')})"
    if key == "tts_endpoint":
        return _edit_tts_endpoint(key, val, app)
    if key == "tts_health":
        tep = _tts_ep()
        th = _tts_health(str(tep.get("base_url") or ""))
        if not th:
            return f"✗ {tep.get('base_url')} not answering"
        return (f"tts {th.get('status') or '?'} · "
                f"{th.get('voice_count') or 0} voice(s) · "
                f"{th.get('vram_mb') or '?'} MB · "
                f"backend {tep.get('backend')}")[:78]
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
        return f"ASR {nxt.upper()} requested · completion unconfirmed; refresh service status"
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
        return f"Local LLM {nxt.upper()} requested · completion unconfirmed; refresh service status"
    if key == "tts_voices":
        on = val != "on"
        action = "start" if on else "stop"
        subprocess.Popen(["systemctl", "--user", action, "starlight-ggml-tts.service"],
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return ("native GGML TTS starting (~3s) ✓" if on
                else "native GGML TTS stopping — port freed ✓")
    # Pocket worker handler REMOVED (2026-10-17): pocket-tts retired from this
    # project. GSV-TTS-Lite is the only engine now.
    if key == "mic":
        dev = "analog" if val == "default" else "default"
        return f"mic → {dev} (voice loop restarting)" if _post(
            "/mic", {"device": dev}) else _post_failure()
    if key == "test_moon":
        return ("moonlight wake fired — speak now" if _post(
            "/wake/test", {"persona": "moonlight"}) else _post_failure())
    if key == "test_zt":
        return ("zero_two wake fired — speak now" if _post(
            "/wake/test", {"persona": "zero_two"}) else _post_failure())
    if key == "speak_test":
        # Drive the TTS engine directly (:9880). The old path POSTed /chat to
        # :8760 (the voice loop) and reported "engine offline" whenever that
        # loop was down, even though TTS was perfectly healthy.
        tep = _tts_ep()
        r = _tts("/say", {"text": "Say hello in one short sentence.",
                         "voice": "moonlight", "play": True}, timeout=30)
        if r is None:
            return f"✗ {tep.get('base_url')} not answering"
        return "moonlight speaking — listen"
    if key == "speak_sad":
        r = _tts("/say", {"text": "Oh... I missed you so much. Where "
                                   "were you all day?",
                          "voice": "moonlight", "play": True},
                 timeout=30)
        return "moonlight spoken ✓" if r is not None else "✗ tts offline"
    if key == "tts_hush":
        r = _tts("/stop", {})
        return "tts hushed ✓" if r is not None else "✗ tts offline"
    if key == "tts_preload":
        # warm both voices into VRAM → first reply is instant
        ok = all(_tts("/preload", {"voice": v}, timeout=60) is not None
                 for v in ("qiqi", "zero_two"))
        return "voices preloaded ✓" if ok else "✗ tts offline (VRAM?)"
    if key == "setup_wizard":
        # the first-run wizard (kit r3-02) — the door for anyone who
        # skipped it, and for a quick re-configure
        if app is None:
            return "✗ open Settings (F5) to run the setup wizard"
        from .setup import SetupStep
        try:
            app.call_from_thread(app.push_screen, SetupStep(0))
        except Exception:
            app.push_screen(SetupStep(0))
        return "running the setup wizard…"
    if key == "wake_replay":
        # 2026-09-24: real replay now — POST re-fires the last wake handler
        # (GET /debug/wake was telemetry-only and the old label lied).
        ok = _post("/debug/wake/replay", {})
        return ("last wake replayed ✓" if ok else "✗ engine offline / tts playing")
    if key == "ui_theme":
        from ..theme import ALL_THEMES
        cur = getattr(app, "theme", None) if app else None
        cur = theme.canonical(cur or _ui_theme())
        names = [t.name for t in ALL_THEMES]
        nxt = names[(names.index(cur) + 1) % len(names)] \
            if cur in names else names[0]
        from ..cockpit_themes import remember
        if not remember(nxt):
            return "Theme save failed; selection was not applied."
        _ui_theme(nxt)
        if app is not None:  # reactive → UI thread (run() is a worker)
            app.call_from_thread(setattr, app, "theme", nxt)
        return f"ui theme → {nxt} ✓"
    if key == "refresh":
        from .. import cadence
        try:
            cadence.save_ms(cadence.next_ms(cadence.MS))
        except (OSError, ValueError) as exc:
            return "Refresh save result unconfirmed; reopen settings to verify." if getattr(exc, "committed", False) else "Refresh save failed; interval was not changed."
        if app is not None:
            cadence.after_run(key, app)
        return f"ui refresh → {cadence.MS}ms ✓"
    return f"✗ unhandled {key}"


# The kit's F5 footer advertises "←→ nudge" on a number row. `run()` walks
# a row FORWARD (the next value in its cycle); `nudge()` walks it in EITHER
# direction, so the chip is a real key instead of a decoration. The POST
# carries the new ABSOLUTE value — the engine's /config shape — so a
# reverse step is exactly as safe as a forward one.
#
# key -> (lo, hi, step, decimals)
NUDGE = {
    "wake_moon": (0.10, 0.90, 0.05, 2),
    "wake_zt": (0.10, 0.90, 0.05, 2),
    "vad_sil": (0.3, 3.0, 0.1, 1),
    "vad_conf": (0.10, 0.90, 0.05, 2),
    "vad_gate_thr": (0.30, 0.90, 0.05, 2),
    "bi_rms": (0.02, 0.20, 0.01, 2),
}


def nudge(key: str, delta: int) -> str:
    """Step a numeric setting up or down → ack line.

    Clamps at the row's ends (the kit's ◀ ▶ stop there — they do not
    wrap) and refuses anything that is not a number.
    """
    spec = NUDGE.get(key)
    if not spec:
        return f"✗ {key} is not a number"
    lo, hi, step, nd = spec
    items = {k: (val, kind)
             for _sec, _lbl, val, kind, k in actions(force=True)}
    item = items.get(key)
    if not item:
        return f"✗ unknown action {key}"
    val, kind = item
    if kind == "live":  # a read-only telemetry row — nothing to write
        return f"{key}: {val} (read-only)"
    cur = _f(val, lo)
    nxt = round(min(hi, max(lo, cur + delta * step)), nd)
    if abs(nxt - cur) < 1e-9:
        return f"✗ {key} at its limit ({nxt:g})"
    if key in ("wake_moon", "wake_zt"):
        who = "moonlight" if key == "wake_moon" else "zero_two"
        ok = _post("/config", {"wake": {"threshold": {who: nxt}}})
        return f"{who} thr {nxt:.2f} ✓" if ok else _post_failure()
    if key == "vad_sil":
        ok = _post("/config", {"vad": {"silence_threshold": nxt}})
        return f"vad silence {nxt:.1f}s ✓" if ok else _post_failure()
    if key == "vad_conf":
        ok = _post("/config", {"vad": {"speech_confidence": nxt}})
        return f"vad confidence {nxt:.2f} ✓" if ok else _post_failure()
    if key == "vad_gate_thr":
        ok = _post("/config", {"vad_gate": {"speech_on": nxt}})
        return f"vad gate thr {nxt:.2f} ✓" if ok else _post_failure()
    if key == "bi_rms":
        ok = _post("/config", {"barge_in": {"rms_threshold": nxt}})
        return f"barge-in rms {nxt:.2f} ✓" if ok else _post_failure()
    return f"✗ {key} is not a number"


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
    "desktop_access": "ACCESS",
    # The kit's F5 taxonomy (goal-05) leads: Audio · Wake & VAD · ASR ·
    # Voice · Interface — then OUR extra sections, which have no kit
    # counterpart. The rows are ours (the engine's real knobs); only the
    # grouping follows the kit, so the frame's top reads like the kit's
    # without losing a section of ours.
    #
    # AUDIO — what the mic hears
    "mic": "AUDIO", "aec": "AUDIO", "setup_wizard": "AUDIO",
    # WAKE & VAD — hearing her name, and where a sentence ends
    "wake": "WAKE & VAD", "wake_sens": "WAKE & VAD",
    "wake_moon": "WAKE & VAD", "wake_zt": "WAKE & VAD",
    "wake_words_ml": "WAKE & VAD", "wake_words_zt": "WAKE & VAD",
    "clap": "WAKE & VAD", "wake_replay": "WAKE & VAD",
    "test_moon": "WAKE & VAD", "test_zt": "WAKE & VAD",
    "vad_on": "WAKE & VAD", "vad_sil": "WAKE & VAD",
    "semantic": "WAKE & VAD", "vad_conf": "WAKE & VAD",
    "vad_gate_thr": "WAKE & VAD", "vad_gate_backend": "WAKE & VAD",
    # ASR — what turns the sound into words
    "asr_device": "ASR", "asr_stream": "ASR", "asr_vad_gate": "ASR",
    "asr_smart_endpoint": "ASR", "asr_backend": "ASR",
    "asr_service_url": "ASR", "asr_legacy_ws": "ASR",
    # VOICE — who may speak, and how she sounds
    # voice_qiqi/voice_mi renamed (2026-10-17): the engine exposes PERSONAS
    # (moonlight, zero_two). 'mi' is Pocket-only and had no engine voice.
    "voice_moonlight": "VOICE", "voice_zero_two": "VOICE",
    "tts_dtype": "VOICE", "tts_stream": "VOICE",
    "pace_moonlight": "VOICE", "pace_zero_two": "VOICE",
    "emotion_moonlight": "VOICE", "emotion_zero_two": "VOICE",
    "tts_alive": "VOICE",
    "tts_preload": "VOICE", "tts_hush": "VOICE",
    # TTS ROUTING (2026-10-16): backend selection + editable API endpoint.
    # Grouped under VOICE ("who is allowed to speak, and how she sounds"),
    # which is where tts_engine/tts_voices already live; the rows' section
    # label is vestigial — grouping resolves through GROUP_OF only.
    "tts_backend": "VOICE", "tts_endpoint": "VOICE",
    "tts_health": "VOICE", "tts_streaming": "VOICE",
    # BARGE-IN — interrupting each other
    "bi_rms": "BARGE-IN", "backchannel": "BARGE-IN",
    # ASSISTANT — the loop and its manners
    "voice_loop": "ASSISTANT", "predict": "ASSISTANT", "heartbeat": "ASSISTANT",
    "chat_speak": "ASSISTANT", "fast_reply": "ASSISTANT",
    "speak_test": "ASSISTANT",
    # speak_sad REMOVED (2026-10-17): it was an emotion-tagging demo, and the
    # Lite engine has no emotion-tag path. speak_test covers the real check.
    # BRAIN — the model and where it runs
    "llm_mode": "BRAIN", "llm_local_only": "BRAIN", "llm_device": "BRAIN",
    "llm_stream": "BRAIN", "llm_reasoning": "BRAIN",
    "llm_router_url": "BRAIN", "llm_local_url": "BRAIN",
    "llm_cloud_model": "BRAIN", "llm_local_model": "BRAIN",
    "llm_detected_model": "BRAIN", "llm_detected_id": "BRAIN",
    "llm_detected_context": "BRAIN", "llm_discovery_state": "BRAIN", "llm_available_models": "BRAIN",
    "llm_trained_context": "BRAIN", "llm_quantization": "BRAIN",
    "agent_runtime": "BRAIN", "provider_key": "BRAIN",
    "provider_effective": "BRAIN", "provider_effective_model": "BRAIN",
    "provider_cloud_state": "BRAIN", "provider_local_state": "BRAIN",
    # IDENTITY — who is in the room
    "verify_on": "IDENTITY",
    # MEMORY — where the silicon goes
    "vram": "MEMORY",
    # INTERFACE — this shell only
    "refresh": "INTERFACE", "ui_theme": "INTERFACE",
}
# The rail's names — the kit's casing ("Wake & VAD", "ASR"), not .title()'s
# ("Wake & Vad", "Asr").
GROUP_LABEL = {
    "AUDIO": "Audio", "WAKE & VAD": "Wake & VAD", "ASR": "ASR",
    "VOICE": "Voice", "INTERFACE": "Interface", "BARGE-IN": "Barge-In",
    "ASSISTANT": "Assistant", "BRAIN": "Brain", "IDENTITY": "Identity",
    "MEMORY": "Memory", "LEGACY": "Legacy",
}

GROUP_ORDER = ["AUDIO", "WAKE & VAD", "ASR", "VOICE", "INTERFACE",
               "BARGE-IN", "ASSISTANT", "BRAIN", "IDENTITY", "MEMORY",
               "ACCESS", "LEGACY"]
GROUP_FLAVOUR = {
    "ACCESS": "Approval mode for host commands, files, apps and browser actions",
    "AUDIO": "what the mic hears, and what she hears of herself",
    "WAKE & VAD": "how clearly she has to hear her name, and where a "
                  "sentence ends",
    "ASR": "what turns the sound into words",
    "VOICE": "who is allowed to speak, and how she sounds doing it",
    "INTERFACE": "this shell only — nothing here touches the engine",
    "BARGE-IN": "whether you can cut her off, and how loud you must be",
    "ASSISTANT": "the loop itself — listen, think, answer, stay out of it",
    "BRAIN": "which model answers, where it runs, how much it may think",
    "IDENTITY": "recognising the voice in the room before she replies",
    "MEMORY": "what is resident on the GPU right now",
    "LEGACY": "gated wake controls kept for reference while listen-all is on",
}

# P1 sliders: lo, hi, step (read from run()), plus a reference tick.
SLIDERS = {
    # hi must match run()'s cyc(val, 0.10, 0.90, 0.05) or a value above the
    # cap renders as a permanently full bar
    "wake_moon": (0.10, 0.90, 0.05, 0.30),
    "wake_zt": (0.10, 0.90, 0.05, 0.15),
    "vad_sil": (0.3, 3.0, 0.1, 0.9),
    "bi_rms": (0.02, 0.20, 0.01, 0.06),
}
# P1 pills: the exact cycle walk() each key takes (from run()).
PILLS = {
    "wake_sens": ["high", "normal", "strict"],
    # tts_dtype REMOVED (2026-10-17): dtype is fixed at model load, so the row
    # is read-only ('live') and has no cycle to walk. PILLS must contain only
    # cycle rows or the strip highlights nothing — asserted by the F5 suite.
    "asr_device": ["gpu", "cpu", "off"],
    "llm_device": ["gpu", "cpu", "off"],
    "mic": ["default", "analog"],
    # refresh / ui_theme derive their options from cadence.CYCLE and
    # theme.ALL_THEMES at paint time — hardcoding here went stale once already.

}

# P1 live-reading meters: explicit scale per key (lo, hi) for the mini bar
# beside numeric live values. Only toggle rows with a numeric reading reach
# the numeric render path (pill/slider cycle rows render their own config
# meter) — wake and verify_on are exactly that pair. One shared 0..1
# assumption would paint the wake score wrong the day its scale moves.
LIVE_BARS = {
    "wake": (0.0, 1.0),          # last wake score
    "verify_on": (0.0, 1.0),     # last speaker-verify score
}
LIVE_BAR_W = 9                   # visible cells: space + 8 bar cells

# P4 detail prose — what it does / touch when / what it costs / related.
DOCS = {
    "desktop_access": ("Choose Ask or Full system access for this Linux account.",
                       "Ask opens an exact approval review; Full system access runs requested tools without engine prompts.",
                       "Saved across restarts. Full mode uses your existing Linux user permissions.",
                       "F9 · Review pending"),
    "voice_moonlight": ("Park or unpark the Moonlight voice (custom-trained "
                        "qiqi weights) in VRAM — the voice you hear by "
                        "default.",
                        "She is silent and the GPU has the room for "
                        "something else.",
                        "A model load. She will not answer for a few "
                        "seconds.",
                        "voice_zero_two · tts_preload · tts_dtype"),
    "voice_zero_two": ("Park or unpark Zero Two (custom-trained hu_tao "
                       "weights) in VRAM.",
                       "You want her available before a session starts.",
                       "A model load, plus one more resident model.",
                       "voice_moonlight · tts_preload"),
    **{
        f"pace_{who}": (
            f"Default speaking pace for {label}. Choose conversational, measured, soft or brisk.",
            "Adjust delivery for future speech without reloading the voice.",
            "Takes effect in the running TTS service. Read-only when unavailable.",
            f"emotion_{who} · voice_{who}",
        ) for who, label in (("moonlight", "Moonlight"), ("zero_two", "Zero Two"))
    },
    **{
        f"emotion_{who}": (
            f"Default emotional tone for {label}. Auto lets the engine choose.",
            "Choose a consistent tone or return to automatic expression.",
            "Takes effect in the running TTS service. Read-only when unavailable.",
            f"pace_{who} · voice_{who}",
        ) for who, label in (("moonlight", "Moonlight"), ("zero_two", "Zero Two"))
    },
    "tts_dtype": ("Precision the engine loaded with. READ-ONLY: dtype is "
                  "fixed when the model is loaded, so it cannot be toggled "
                  "live. Restart with LITE_TTS_HALF=0 for fp32.",
                  "You want fp32 for accuracy, or fp16 for speed.",
                  "A full model reload. fp16 is roughly 2x faster here and is "
                  "the default; fp32 cannot use flash-attn.",
                  "tts_backend · voice_moonlight"),
    "tts_stream": ("GSV-TTS-Lite always yields audio as it is synthesised — "
                   "there is no non-streaming mode to switch to, so this row "
                   "reports a capability, not a setting.",
                   "Barge-in feels dead — you cannot interrupt a finished "
                   "clip.",
                   "Nothing. Streaming is inherent to this engine.",
                   "bi_rms · backchannel · tts_streaming"),
    "tts_alive": ("Whether the GSV-TTS-Lite engine is actually answering on "
                  ":9880. Reads the live /health probe, not a systemd unit — "
                  "a process existing is not readiness.",
                  "You want to know if speech will work before a session.",
                  "Read-only probe, 2 s timeout. Start the engine with "
                  "engines/tts/run_lite_tts.sh --bg.",
                  "tts_backend · tts_endpoint · tts_health · tts_voices"),
    "tts_preload": ("Warm the Moonlight and Zero Two voices into VRAM so "
                    "the first reply is instant.",
                    "The first answer of a session is slow.",
                    "A load pass. Nothing toggles.",
                    "voice_moonlight · tts_dtype · tts_alive"),
    "tts_hush": ("Stop whatever is being synthesised right now.",
                 "She is talking and you want it to end.",
                 "Nothing. Pure control call.",
                 "bi_rms · tts_stream"),
    # WAKE WORDS (2026-10-17): the words she answers to, edited live.
    "wake_words_ml": ("Words ASR must hear before Moonlight answers. Comma"
                      "-separated spellings the model actually produces.",
                      "She mangles her name, or you want a different one.",
                      "Nothing. Hot — takes effect on the next utterance.",
                      "wake · wake_sens · wake_moon"),
    "wake_words_zt": ("Same for the zero_two persona.",
                      "Same.",
                      "Nothing. Hot.",
                      "wake · wake_sens · wake_zt"),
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
    "vad_conf": ("How sure the VAD must be that a frame is speech before it counts.",
                 "Fan/TV noise keeps the mic open, or quiet speech is missed.",
                 "Nothing. Hot.", "vad_sil · vad_gate_thr"),
    "vad_gate_thr": ("The FireRed/omnivad gate probability — the first filter "
                     "in front of everything.",
                     "The gate opens on noise, or never opens on a soft voice.",
                     "Nothing. Live-tunable, no restart.", "vad_conf · vad_on"),
    "semantic": ("Sentence boundary taken from meaning, not just silence.",
                 "She ends sentences too early on long thoughts.",
                 "Nothing. Hot.", "vad_sil"),
    "tts_streaming": ("A global streaming switch is available only when the selected TTS backend supports it.",
                      "GSV Lite streams internally and does not expose this global switch.",
                      "Unsupported or unreported capabilities are read-only; no change is sent.", "tts_stream · bi_rms"),
    "vad_gate_backend": ("Read-only: which VAD the engine chose when it booted.",
                         "You want to know what is actually driving the gate.",
                         "Nothing to change here — boot-time decision.",
                         "vad_on"),
    "mic": ("Which capture pipewire opens.",
            "default = the device you last used, analog = the raw line-in.",
            "The voice loop restarts, so it drops a few seconds of audio.",
            "aec · vad_on"),
    "setup_wizard": ("The first-run setup, reopened: microphone, wake words, "
                     "voice, model.",
                     "It is what a new user sees on their first launch.",
                     "The mic step restarts the voice loop to apply the "
                     "choice.",
                     "mic · wake_words_ml · voice_moonlight"),
    "asr_device": ("Where recognition runs. On the service backend the "
                   "watchdog-critical :8780 unit is shown live; the "
                   "gpu/cpu/off cycle drives the legacy parakeet units.",
                   "The GPU is out of room, or recognition is too slow.",
                   "MODEL LOAD — several seconds while the unit comes up.",
                   "llm_device · asr_backend"),
    "asr_stream": ("Emit partial transcripts while you are still talking. "
                   "Off = batch-transcribe on silence.",
                   "The caption box sits blank until you finish.",
                   "Nothing. Hot.", "vad_sil · llm_stream"),
    "asr_vad_gate": ("Stream audio to the service only while the FireRedVAD "
                     "gate hears speech — room tone never reaches the GPU.",
                     "The GPU is busy and ASR must not compete with LLM/TTS.",
                     "Nothing. Runtime switch — the next turn takes it.",
                     "asr_stream · asr_device"),
    "asr_smart_endpoint": ("Close the mic 250 ms after the live transcript "
                           "ends in . ? ! instead of waiting out the "
                           "incomplete-thought timeout.",
                           "You speak in short complete sentences.",
                           "A pause right after a full stop can split the "
                           "turn. Runtime switch — next partial takes it.",
                           "asr_stream · vad_sil"),
    "asr_backend": ("Where recognition runs: the starlight-asr service :8780, "
                    "or the legacy parakeet :8765.",
                    "You moved or stopped one of the two ASR servers.",
                    "The next turn reconnects — no model load on service.",
                    "asr_service_url · asr_device"),
    "asr_service_url": ("Endpoint of the starlight-asr service. http://host:port "
                        "builds ws://host:port/v1/asr/stream.",
                        "The service runs on another port or host.",
                        "Persisted; the next turn reconnects. No restart.",
                        "asr_backend · asr_stream"),
    "asr_legacy_ws": ("WebSocket of the legacy parakeet ASR (:8765).",
                      "Only used when ASR backend = legacy.",
                      "Persisted; the next turn reconnects. No restart.",
                      "asr_backend · asr_device"),
    "tts_backend": ("Which TTS engine serves speech: gsv_lite (GSV-TTS-Lite, "
                    "the active engine) or gpt_sovits (the known-good "
                    "Moonlight engine, stopped but recoverable). Both serve "
                    ":9880 — the switch records intent only and does not "
                    "start or stop anything.",
                    "You want the lighter engine, or you are rolling back.",
                    "Selection only — it does NOT start or stop a service. "
                    "Use TTS voices (GPU), or scripts/rollback_tts.sh to "
                    "return to GPT-SoVITS.",
                    "tts_endpoint · tts_health · tts_voices"),
    "tts_endpoint": ("Base URL of the active TTS API, e.g. "
                     "http://127.0.0.1:9880. The health probe uses it "
                     "directly.",
                     "The engine moved to another host or port.",
                     "Persisted to ~/.local/state/starlight/tts_endpoints.json; "
                     "no service restart needed.",
                     "tts_backend · tts_health"),
    "tts_health": ("Live /health of the resolved TTS endpoint: status and "
                   "resident voice count. Flags 'degraded' and a port that "
                   "does not match the selected backend.",
                   "You want to know whether the TTS API actually answers "
                   "— a process existing is not readiness.",
                   "Read-only probe, 2 s timeout. Offline is a state, not "
                   "an error.",
                   "tts_backend · tts_endpoint · tts_voices"),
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
    "speak_test": ("Say a test line in Moonlight's voice (custom-trained "
                   "qiqi weights). Drives the TTS engine directly on :9880.",
                   "You want to confirm synthesis works right now.",
                   "A few seconds of audio.", "tts_hush · tts_preload"),
    "llm_mode": ("Choose Local, Cloud, or Cloud → local fallback.",
                 "Open the provider editor to choose the saved next-turn route.",
                 "Combined may fall back before effects, preserving passive observations. Save does not test the connection.",
                 "provider_cloud_state · provider_local_state"),
    "provider_effective": ("Configured provider for the next turn.", "Read-only routing state.",
                           "A separate test proves connection and native tool support.", "llm_mode"),
    "provider_effective_model": ("Configured model for the next turn.", "Read-only model selection.",
                                 "This is not a claim that a request succeeded.", "llm_cloud_model"),
    "provider_cloud_state": ("Latest explicit cloud connection test.", "Open to test saved cloud settings.",
                             "A harmless native tool call checks the saved provider; it performs no OS action.", "llm_mode"),
    "provider_local_state": ("Latest explicit local connection test.", "Open to test saved local settings.",
                             "Save edits before running a test.", "llm_local_model"),
    "llm_router_url": ("Base URL of the OmniRouter (cloud brain), e.g. "
                       "http://127.0.0.1:20128/v1.",
                       "The router moved to another port or host.",
                       "Persisted; the next turn uses it. No restart.",
                       "llm_mode · llm_cloud_model"),
    "llm_local_url": ("Base URL of the local llama.cpp server, e.g. "
                      "http://127.0.0.1:8081/v1.",
                      "The local LLM moved to another port or host.",
                      "Persisted; the next turn uses it. No restart.",
                      "llm_mode · llm_device"),
    "agent_runtime": ("One native model tool loop for speech and text.",
                      "Universal mode uses the configured model on every awake request.",
                      "Permission checks remain outside the model.", "provider_key · llm_mode"),
    "provider_key": ("Credentials are stored separately with owner-only permissions.",
                     "Open this row to replace or remove the saved key with a masked input.",
                     "Keys are never shown here or sent in prompts.", "llm_mode"),
    "llm_local_model": ("Auto detects the single served model, even after a model swap.",
                        "For multiple advertised models, select the exact API ID.",
                        "Model changes apply on the next turn.", "llm_local_url"),
    "llm_detected_model": ("Actual loaded GGUF or model name from the local endpoint.", "Read-only.", "Refreshes automatically.", "llm_local_url"),
    "llm_detected_id": ("Exact model identifier used in inference requests.", "Read-only.", "Discovered from /models.", "llm_local_model"),
    "llm_detected_context": ("Server-reported runtime context window, not training maximum.", "Read-only.", "Unknown when the server does not report it.", "llm_local_url"),
    "llm_trained_context": ("Training context reported by the model server, not usable runtime capacity.", "Read-only.", "Unknown when not reported.", "llm_detected_context"),
    "llm_quantization": ("Quantization reported by the served model metadata.", "Read-only.", "Unknown when not reported.", "llm_detected_model"),
    "llm_available_models": ("IDs currently returned by the local model catalog.", "Choose one in Local model selection for multi-model servers.", "Refreshes automatically.", "llm_local_model"),
    "llm_discovery_state": ("Connection and advertised native tool capability.", "Read-only.", "Never claims an offline model is ready.", "llm_local_url"),
    "llm_cloud_model": ("Model id sent to the router (e.g. "
                        "Google-gemini-ultra-faster).",
                        "A model alias changed or hangs — pick another router id.",
                        "Persisted; used on the next cloud turn.",
                        "llm_mode · llm_router_url"),
    "llm_local_only": ("Toggle local-only routing versus cloud with local fallback.",
                       "You want nothing leaving the machine.",
                       "Nothing. Hot.", "llm_mode · llm_device"),
    "llm_device": ("Where the language model runs: gpu, cpu, or off.",
                   "You need VRAM back for a voice, or want more speed.",
                   "MODEL LOAD — several seconds.", "asr_device · vram"),
    "llm_stream": ("Stream tokens into the caption box as they arrive.",
                   "Captions land in one block at the end.",
                   "Nothing. Hot.", "llm_reasoning · chat_speak"),
    "llm_reasoning": ("Enable native reasoning for each bundled local-agent model call.",
                      "Hard questions. Costs seconds, buys quality.",
                      "Final replies are buffered before TTS; provider support varies.", "llm_stream · fast_reply"),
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
    "realtime": [("llm_mode", "local", 3), ("wake", "listen-all", 1),
                 ("verify_on", "off", 0), ("heartbeat", "off", 0),
                 ("backchannel", "off", 0), ("llm_reasoning", "off", 0),
                 ("asr_stream", "on", 0), ("tts_streaming", "on", 0),
                 ("chat_speak", "on", 0), ("voice_loop", "on", 0)],
    "night": [("voice_loop", "on", 0), ("predict", "off", 0),
              ("backchannel", "off", 0), ("heartbeat", "off", 0),
              ("chat_speak", "off", 0)],
    "focus": [("predict", "off", 0), ("backchannel", "off", 0),
              ("llm_reasoning", "on", 0), ("clap", "off", 0)],
    "shared": [("wake", "listen-all", 1), ("verify_on", "on", 0),
               ("voice_moonlight", "on", 0), ("voice_zero_two", "on", 0)],
    "lab": [("aec", "off", 0), ("asr_stream", "on", 0),
            ("vad_on", "on", 0), ("semantic", "off", 0)],
}
PRESET_DESC = {
    "realtime": "local voice · no wake word · no verification",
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
    if not any(val.get(k) == "on" for k in ("voice_moonlight",
                                            "voice_zero_two")):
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
            lines.append(f"[bold {theme.NOVA}]{list(PRESET_DESC).index(name)+1} {name:<8}[/] {desc[:36]}")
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
        idx = {"1": 0, "2": 1, "3": 2, "4": 3, "5": 4}.get(low)
        if idx is None and low in PRESET_DESC:
            idx = list(PRESET_DESC).index(low)
        if idx is not None and idx < len(PRESET_BUNDLES):
            self.dismiss(list(PRESET_BUNDLES)[idx])
            ev.stop()


class WakeWordScreen(ModalScreen[tuple | None]):
    """Edit one persona's wake words (comma separated).

    The wake word is DATA now — ASR writes what it hears ("Mel mite") and
    the engine matches the transcript, so renaming her must not require
    editing engine source. Submit → POST /config {"wake_words": {...}},
    which persists to ~/.local/state/starlight/wake_words.json.
    """

    DEFAULT_CSS = """
    WakeWordScreen { align: center middle; }
    #wake-words {
        width: 74; height: auto; max-height: 100%;
        padding: 1 2; background: $surface; border: round $accent;
    }
    #wake-words Input { width: 100%; }
    """

    def __init__(self, persona: str, words: list[str]) -> None:
        super().__init__()
        self.persona = persona
        self.current = ", ".join(words)

    def compose(self) -> ComposeResult:
        with Vertical(id="wake-words"):
            yield Static(
                f"[b]WAKE WORD · {self.persona}[/]\n"
                f"[dim]What she answers to. FireRed decides speech/silence; "
                f"the ASR transcript decides this. Comma-separated spellings "
                f"the ASR actually produces.[/]")
            yield Input(value=self.current, id="wake-words-input")
            yield Static("[dim]enter save · esc cancel[/dim]")

    def on_input_submitted(self, ev: Input.Submitted) -> None:
        if ev.input.id != "wake-words-input":
            return
        words = [w.strip().lower() for w in ev.value.split(",") if w.strip()]
        self.dismiss((self.persona, words))

    def on_key(self, ev) -> None:
        if ev.key in ("escape",):
            self.dismiss(None)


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


class AsrEditScreen(ModalScreen[str]):
    """Text-entry modal for the editable ASR endpoint rows (F5)."""

    DEFAULT_CSS = """
    AsrEditScreen { align: center middle; }
    #asr-edit {
        width: 76; height: auto; padding: 1 2;
        background: $surface; border: round $accent;
    }
    #asr-edit-input { margin-top: 1; }
    """

    def __init__(self, label: str, current: str, hint: str) -> None:
        super().__init__()
        self._label = label
        self._cur = "" if current in ("", "—") else current
        self._hint = hint

    def compose(self) -> ComposeResult:
        yield Vertical(
            Static(f"[b]{self._label}[/]\n[{theme.DIM}]{self._hint}[/]"),
            Input(value=self._cur, id="asr-edit-input",
                  placeholder="http://127.0.0.1:8780"),
            Static(f"[{theme.DIM}]enter apply · esc cancel[/]"),
            id="asr-edit")

    def on_mount(self) -> None:
        self.query_one("#asr-edit-input", Input).focus()

    def on_input_submitted(self, ev: Input.Submitted) -> None:
        self.dismiss(ev.value)
        ev.stop()

    def on_key(self, ev) -> None:
        if ev.key == "escape":
            self.dismiss(None)
            ev.stop()


class LocalModelPicker(ModalScreen[str]):
    """Select the exact server-advertised ID or automatic discovery."""
    DEFAULT_CSS = """
    LocalModelPicker { align: center middle; }
    #model-picker { width: 80; max-width: 95%; height: auto; max-height: 85%;
                    padding: 1 2; background: $surface; border: round $accent; }
    #model-picker-list { height: auto; max-height: 18; margin: 1 0; }
    """
    def __init__(self, detected, current="auto"):
        super().__init__()
        self._values=model_choices(detected,current)
        self._current=current
        self._advertised=set(detected.get("models") or [])
        self._base=str(detected.get("base_url") or "Configured local API")

    def compose(self) -> ComposeResult:
        options=[]
        for i,value in enumerate(self._values):
            label="Automatic — use the served model" if value=="auto" else value
            if value!="auto" and value not in self._advertised:label+=" (not currently advertised)"
            if value==self._current:label+="  ·  current"
            options.append(Option(Text(label),id=str(i)))
        yield Vertical(
            Static(Text("LOCAL MODEL SELECTION",style="bold")),
            Static(Text(self._base,style="dim")),
            OptionList(*options,id="model-picker-list"),
            Static(Text("↑/↓ select · Enter apply · Esc cancel",style="dim")),
            id="model-picker")

    def on_mount(self):
        options=self.query_one("#model-picker-list",OptionList)
        options.highlighted=self._values.index(self._current) if self._current in self._values else 0
        options.focus()

    def on_option_list_option_selected(self,event:OptionList.OptionSelected):
        index=event.option_index
        if 0<=index<len(self._values):
            self.dismiss(self._values[index])
            event.stop()

    def on_key(self,event):
        if event.key=="escape":
            self.dismiss(None)
            event.stop()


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
        "tts_voices": "toggling gsv-lite engine",
        "tts_alive": "checking engine health",
        "voice_moonlight": "loading voice → VRAM",
        "voice_zero_two": "loading voice → VRAM",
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
            self.query(".set-row").remove()
            self.query(".set-grp").remove()
            self._sig = ()
            self.query_one("#set-list", VerticalScroll).mount(
                Static(offline_line(why), classes="set-dead"))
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
            s = STORE.get("stats") or {}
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
            # S7: normalize the OPTION the same way as the current value, or a
            # hyphenated option (listen-all) never matches "listen all" and the
            # strip highlights/previews the wrong neighbour.
            ol = o.lower().replace("-", " ")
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

    def _live_bar(self, key: str, lv: str, budget: int = LIVE_BAR_W) -> str:
        """Magnitude meter beside a numeric reading (research: bars beat
        digits at a glance). Explicit per-key scale — see LIVE_BARS.
        The digit always stays; this is decoration, never the datum, so
        'no room' simply means no bar."""
        rng = LIVE_BARS.get(key)
        v = _num_or_none(lv)
        if rng is None or v is None or budget < LIVE_BAR_W:
            return ""
        lo, hi = rng
        frac = max(0.0, min(1.0, (v - lo) / (hi - lo)))
        return f" {theme.bar(frac, 8, theme.MUTED)}"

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
                _b = self._live_bar(key, lv)
                if len(cfg) + len(lv) + 3 + LIVE_BAR_W <= width and _b:
                    return (f"[{theme.MUTED}]{cfg}[/] [{theme.DIM}]▸ "
                            f"{lv}[/]{_b}")
                if len(cfg) + len(lv) + 3 <= width:
                    return f"[{theme.MUTED}]{cfg}[/] [{theme.DIM}]▸ {lv}[/]"
                return f"[{theme.MUTED}]{cfg[:width]}[/]"
            _b = self._live_bar(key, lv, room - 1)
            if _b:
                room = max(4, room - LIVE_BAR_W)
            return f"[{theme.MUTED}]{lv}[/]{_b}" + (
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
        self.query(".set-row").remove()
        self.query(".set-grp").remove()
        # the offline chip (_dead) is a bare Static — without this it stayed
        # above the freshly loaded rows after a successful `r` retry
        self.query(".set-dead").remove()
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
        # S2: skip rows the loop below will hide (collapsed group, or a
        # "/" filter miss) — otherwise arrows walk onto invisible rows and
        # Enter toggles a setting the user cannot see.
        def _off(r: tuple) -> bool:
            g = GROUP_OF.get(r[4], "")
            lbl = self._strip(r[1])
            hay = f"{lbl} {g} {r[4]} {self._strip(r[2])}".lower()
            return bool((g in self._shut and not f) or (f and f not in hay))

        # "edit" rows are selectable too — without this the ↑↓ walk skipped
        # the ASR/LLM URL rows and Enter could never open their modal
        # ("we can't modify asr setting like url" — 2026-10-16).
        self._sel_keys = [r[4] for r in rows
                          if r[3] in ("toggle", "cycle", "action", "edit")
                          and not _off(r)]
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
            mk = {"toggle": " ", "cycle": "⟳", "action": "", "live": "·",
                  "edit": "✎"}[act]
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
                    "edit": "enter edits it",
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
            try:
                with _ur.urlopen(url, timeout=2) as r:  # noqa: S310 - loopback-only, guarded above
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
            f"⧗ {target} still loading after 5min — check F3/F6")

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
        failed: list[str] = []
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
                self.app.call_from_thread(self.refresh_rows)
                return
            self._pending = None
            if isinstance(ack, str) and ack.startswith("✗"):
                failed.append(key)      # S4: half-applied bundles used to be
                continue                # reported as a clean apply
            if isinstance(ack, str):
                self._applied[key] = _t.time()
        note = (f" · {len(failed)} failed: {', '.join(failed[:3])}"
                if failed else "")
        status = "partly applied" if failed else "applied"
        self.app.call_from_thread(self._clear_pending,
                                  f"preset {self._preset} {status}{note}")
        self.app.call_from_thread(self.refresh_rows)
