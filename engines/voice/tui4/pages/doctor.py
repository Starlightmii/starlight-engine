"""F6 Doctor — diagnose "she's ignoring you": real checks, one truth.

F6 rebuild (2026-10-06, Part B P0..P5):
  ONE SOURCE OF TRUTH per row: a fresh probe always beats an engine
  event. Events older than the engine's own re-alert cooldown
  (ALERT_COOLDOWN_S, system_monitor.py) are HISTORY, not state — they age
  out of the log instead of contradicting the probe (the headline bug:
  the ASR row read ◉ up while the log shouted crit down, 60 minutes apart).
  Probe up + fresh down-event = ⚠ FLAP, shown, never silently green.
  Every row stamps its source + how long ago it was measured.
  Remediation: enter restarts the row's unit (confirm modal first).
  w pauses or resumes automatic checks. Manual refresh remains available.
  d = detail (what the check means, its sparkline, its restart target).
  x = save report. Rows are severity-ordered; root-cause notes verified
  against actual unit deps. Header-triad agreement asserted in-render.
  Raw telemetry stays under LOG; 'r' re-runs.

Probes (each → verdict + source + detail + restart unit per §R3.4):
  engine :8760 /health       voice loop service        capture device switch
  tui loop lag               turn trace (turns.jsonl)
  vad gate (FireRed)         asr backend :8780         asr stream :8780
  llm local :8081            llm router :20128         sovits TTS :9880
  local storage & memory     orchestrator :8771        HF token / wake thr
  The asr stream row reads /health/ready of the service backend: engine
  state, event-loop lag percentiles and stream counters (rx/processed/
  dropped, active). The turn trace row is the last turn's stage summary
  from ~/.local/state/starlight/turns.jsonl (the JSONL sink added with
  the turn_trace stage contract).
  LLM rows use the latest configured route or a fresh /stats reading.
  A service outside that route may be idle.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import deque
from collections.abc import Callable
from typing import TYPE_CHECKING, cast

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import DataTable, Sparkline, Static

from .. import theme, widgets
from ..exports import write_report
from ..power import live_power, service_busy
from ..store import STORE, alternate_route, route_info as _roster_route, service_ports, speech_route
from ..kitwidgets import (KV, STATUS, DoctorHero, IncidentTimeline,
                          IssueCard, LatencyHistogram, ModelRoster, PortGrid,
                          call_ui, card, pal)
from ..theme import STATUS_GLYPH

if TYPE_CHECKING:  # circular at runtime (app.py imports this page
    from ..app import StarlightApp

OK, WARN, FAIL = (STATUS_GLYPH["ok"], STATUS_GLYPH["warn"],
                  STATUS_GLYPH["err"])   # memory.py imports these glyph pairs
COLOR = {"ok": theme.HEALTHY, "warn": theme.WAITING, "fail": theme.FAILED}
# a check's level -> the status glyph/colours it paints with. "standby"
# means the service has been intentionally paused.
_STATUS_OF = {"ok": "ok", "warn": "warn", "standby": "standby"}
# severity order: what's broken reads first, not what's comfortable
SEV = {"fail": 0, "warn": 1, "standby": 2, "ok": 2}
GLYPH = {"ok": OK, "warn": WARN, "fail": FAIL, "flap": WARN}

# system_monitor re-alerts the same key every 300s while a fault lives;
# an older event is history. ONE constant, used by both the log filter
# and the flap verdict — so the log can never disagree with a row by drift.
ALERT_COOLDOWN_S = 300.0
HIDDEN_REFRESH_S = 30.0
PARTIAL_PAINT_INTERVAL_S = .25

# (level, message, source label, what-it-means, restart unit or "")
Probe = tuple[str, str, str, str, str]


def _port_open(port: int, host: str = "127.0.0.1", t: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=t):
            return True
    except OSError:
        return False

def _url(path: str, port: int, timeout: float = 2.0, *, accept_503: bool = False):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}",
                                    timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as exc:
        with exc:
            # ASR deliberately sends readiness telemetry on degraded 503
            # too. Only its Doctor rows opt in; other probes remain strict.
            if accept_503 and exc.code == 503:
                try:
                    data = json.loads(exc.read(64 * 1024))
                    if isinstance(data, dict) and data.get("state") != "ready":
                        return data
                except (ValueError, OSError):
                    pass
        return None
    except Exception:
        return None

def _svc_state(unit: str) -> str:
    # 2s cap: systemctl can hang on a unit mid-stop (stopping state) and
    # the sweep must never wait on it (test flake 1/6 root cause).
    try:
        r = subprocess.run(["systemctl", "--user", "is-active", unit],
                           capture_output=True, text=True, timeout=2)
        return r.stdout.strip() or "?"
    except Exception:
        return "?"

# ── probes ────────────────────────────────────────────────────────
# Every verdict here is a FRESH measurement made seconds ago. Age is
# stamped by the sweep (one clock, no per-probe timer to drift).

def _c_engine() -> Probe:
    ok = _url("/health", 8760) is not None
    return ("ok" if ok else "fail",
            "running" if ok else
            "down — enter restarts",
            "GET :8760/health",
            "the voice loop's own HTTP surface. If this is down nothing "
            "listens: no wake, no ASR, no replies.",
            "starlight-voice-loop")

def _c_memory_watcher() -> Probe:
    data = _url("/health", 8760)
    report = data.get("memory") if isinstance(data, dict) else None
    src = "GET :8760/health"
    if not isinstance(report, dict):
        return ("standby", "status unavailable", src,
                "This voice service has no memory watcher telemetry.", "")
    if report.get("running") is not True:
        return ("standby", "inactive", src,
                "Automatic consolidation is disabled or still starting.", "")
    state = str(report.get("state", "waiting"))
    retry = _num(report.get("retry_s"))
    if state in ("backoff", "error") or retry > 0:
        return ("warn", f"retry in {max(0, int(retry))}s", src,
                "The last memory pass failed. Check the voice loop journal. "
                "Pending sessions will be retried automatically.", "")
    vault_retry = _num(report.get("vault_retry_s"))
    if vault_retry > 0:
        return ("warn", f"vault retry in {int(vault_retry)}s", src,
                "The vault index is incomplete. Conversation history can still be processed.", "")
    count = max(0, int(_num(report.get("completed"))))
    label = {"waiting": "starting", "busy": "waiting for idle", "foreground": "paused for speech",
             "no-turns": "up to date", "no-archive": "waiting for history",
             "recent": "waiting for idle", "consolidated": "processing history"}.get(state, "running")
    return ("ok", f"{label} · {count} processed", src,
            "Sessions consolidated by the idle watcher since the last voice loop restart.", "")


def _c_storage() -> Probe:
    base = os.getenv("XDG_DATA_HOME", "")
    path = base if os.path.isabs(base) else os.path.expanduser("~")
    src = "disk usage"
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return ("warn", "space unavailable", src, "The data volume could not be measured.", "")
    available = usage.free / 1024**3
    pct = 100 * usage.used / max(1, usage.used + usage.free)
    # Match the voice monitor's early warning before storage gets critical.
    level = "fail" if available < 1 else "warn" if available < 5 or pct >= 88 else "ok"
    return (level, f"{pct:.0f}% full · {available:.1f} GiB free", src,
            "This check covers the filesystem used for local data. "
            "Models on other mounted drives use their own free space.", "")


def _c_voice_loop() -> Probe:
    st = _svc_state("starlight-voice-loop")
    on = st == "active"
    return ("ok" if on else "fail", st if on else f"{st} — enter restarts",
            "systemctl is-active",
            "the systemd unit that runs the wake→ASR→LLM→TTS loop process.",
            "starlight-voice-loop")

def _c_mic() -> Probe:
    try:
        ctl = subprocess.run(["amixer", "-c", "0", "sget", "Capture"],
                             capture_output=True, text=True,
                             timeout=3).stdout
        cap = "on" if "[on]" in ctl else ("off" if ctl else "?")
    except Exception:
        cap = "?"
    return ("ok" if cap == "on" else "warn", f"capture {cap}",
            "amixer Capture",
            "the hardware capture switch. Muted at ALSA level and no "
            "threshold in the world will wake her.", "")

_MANAGED_CHECKS = {"asr backend": "stt", "asr stream :8780": "stt",
                   "llm local :8081": "llm", "sovits TTS :9880": "tts"}


def _standby_probe(name, status):
    """Only a confirmed inactive unit with no managed PIDs is a clean standby."""
    key = _MANAGED_CHECKS.get(name)
    if not key or not isinstance(status, dict):
        return None
    row = (status.get("components") or {}).get(key) or {}
    if row.get("enabled") is not False:
        return None
    mode = str(status.get("requested_mode") or "custom").replace("_", " ")
    if status.get("transitioning"):
        return ("standby", "switching", "/power/status", "Waiting for the engines to settle.", "")
    if (row.get("state") != "inactive" or row.get("pids") != [] or
            row.get("result") != "success" or row.get("gpu_mib") != 0):
        return ("warn", "stop unconfirmed", "/power/status",
                "Check /power. The service or its GPU memory may still be active.", "")
    return ("standby", f"off · {mode}", "/power/status",
            f"Intentionally stopped. Use /power {key} on to resume.", "")


def _alternate_probe(name, stats):
    """Only a selected local endpoint can be checked using its bundled unit."""
    if name not in ("asr backend", "asr stream :8780", "sovits TTS :9880", "llm router :20128"):
        return None
    asr, _ = service_ports(stats)
    port = {"asr backend": asr, "asr stream :8780": 8780,
            "sovits TTS :9880": 9880, "llm router :20128": 20128}.get(name)
    if name == "asr stream :8780" and port != asr:
        return ("standby", "legacy ASR selected", "/stats", "The service stream is idle.", "")
    host = alternate_route(stats, port)
    if not host:
        return None
    stream = stats.get("live_asr")
    if (name == "asr backend" and isinstance(stream, dict) and
            stream.get("active") is True and stream.get("connected") is True):
        return ("ok", f"connected · {host}", "/stats", "The current ASR stream is connected.", "")
    return ("standby", f"custom route · {host}", "/stats",
            "The selected endpoint uses a different address. Its health was not probed here.", "")


def _c_parakeet(stats=None) -> Probe:
    # Probe only the selected decoder. An idle worker cannot establish
    # another backend's readiness. Never probe the raw WebSocket port.
    if stats is None:
        stats = (STORE.get("stats") or {}) if STORE.get("core_up") and STORE.sample_age("stats") <= 6 else {}
    if service_ports(stats)[0] == 8765:
        legacy = _url("/health", 8766) is not None
        return ("ok" if legacy else "fail", "up (legacy :8765)" if legacy else "legacy ASR down",
                "GET :8766/health", "The legacy recognizer is selected in F5.", "parakeet-asr")
    readiness = _url("/health/ready", 8780, accept_503=True)
    svc = isinstance(readiness, dict) and readiness.get("state") == "ready"
    if isinstance(readiness, dict) and not svc:
        level, label = _asr_readiness(readiness)
        return (level, label, "GET :8780/health/ready",
                "The ASR service answered but is not ready to decode speech.",
                "starlight-asr")
    if not svc and _port_open(8780):
        return ("warn", "listening · readiness unavailable", "GET :8780/health/ready",
                "The local port answered without a usable readiness check.", "starlight-asr")
    engine = str(readiness.get("engine") or "").strip().lower() if isinstance(readiness, dict) else ""
    up_label = f"up · {engine} :8780" if engine in ("granite", "parakeet") else "up (starlight-asr :8780)"
    return ("ok" if svc else "fail",
            up_label if svc else "ASR readiness unavailable",
            "GET :8780/health/ready",
            "F5 ▸ ASR selects the speech recognizer. This check follows "
            "the selected service, including legacy Parakeet when enabled.",
            "starlight-asr")

def _llm_mode() -> str | None:
    return STORE.live_llm_mode()

def _c_llm_local() -> Probe:
    m = _llm_mode()
    need = m in ("local", "both")
    activity = (STORE.get("stats") or {}).get("activity") or {}
    local = (activity.get("provider") or {}).get("local")
    if isinstance(local, dict):
        fresh = STORE.get("core_up") and STORE.sample_age("stats") <= 6 and not activity.get("stale")
        state = local.get("state") if fresh else "stale"
        ready = state == "ready"
        label = (local.get("display_model") or local.get("model") or "online") if ready else (
            "status stale" if not fresh else "detecting" if state == "detecting" else
            "unavailable" if state == "unavailable" else "unverified")
        host, _, _ = _roster_route(local.get("base_url"))
        return ("ok" if ready or m == "omni" else "fail" if need and state == "unavailable" else "warn",
                str(label)[:100], host + " /models",
                "Model detection from the configured local API. Change the URL in F5.","")
    up = _port_open(8081)
    return ("ok" if up or m == "omni" else "fail" if need else "warn",
            "up" if up else "local service down" if need else
            "idle (mode omni)" if m == "omni" else "not running · route unknown",
            "tcp :8081",
            "Bundled llama.cpp port probe (model metadata unavailable), the local "
            "fallback used in local/both mode (F5 ▸ Brain). Idle in omni "
            "is normal: it loads on demand.",
            "starlight-llm")

def _c_llm_router() -> Probe:
    up, m = _port_open(20128), _llm_mode()
    need = m in ("omni", "both")
    return ("ok" if up or m == "local" else "fail" if need else "warn",
            "up" if up else "router down" if need else
            "idle (mode local)" if m == "local" else "not running · route unknown",
            "tcp :20128",
            "omniroute — the cloud LLM router, the primary leg in omni/both "
            "mode (F5 ▸ Brain). In local mode the loop never calls it.",
            "omniroute")

def _c_sovits() -> Probe:
    health = _url("/health", 9880)
    if not isinstance(health, dict):
        state, detail = "fail", "unreachable"
    elif health.get("ready"):
        state, detail = "ok", ", ".join(health.get("voices_loaded") or []) or "ready"
    else:
        state, detail = "warn", health.get("error") or health.get("status") or "loading"
    return state, detail, "GET :9880/health", "Readiness of the selected local voice.", "starlight-ggml-tts"

def _c_orchestrator() -> Probe:
    up = _url("/status", 8771) is not None
    return ("ok" if up else "warn", "up" if up else "down",
            "GET :8771/status",
            "the status/events bus the HUD clients read (holo-deck, web "
            "hud). Verified against unit deps: voice-loop is After= this "
            "only (no Requires=), and the loop serves its own /events — "
            "so bus down blinds the HUDs, it does NOT stop your voice.",
            "starlight-engine")

def _c_hf_token() -> Probe:
    have = os.path.exists(os.path.expanduser("~/.hf_token"))
    return ("ok" if have else "warn", "present" if have else "missing",
            "stat ~/.hf_token",
            "HuggingFace token — gated downloads (parakeet, embedding "
            "models) fail without it.", "")

def _c_vad_gate() -> Probe:
    # FireRed wake-gate backend literal via /debug/wake vad_telemetry
    # (same source the re-gate criterion reads: /stats vad_telemetry).
    tel = ((_url("/debug/wake", 8760) or {}).get("vad_telemetry") or {})
    be = str(tel.get("backend", "")) if isinstance(tel, dict) else ""
    if not be:
        snapshot = _url("/debug/wake", 8760) or {}
        gate = snapshot.get("vad_gate") or {}
        vad = snapshot.get("vad") or {}
        be = str(gate.get("backend") or gate.get("backend_name") or
                 (vad.get("source") if vad.get("loaded") else "") or "")
    detail = ("the gate deciding speech-vs-silence before ASR sees a "
              "frame. omnivad / firered = the intended NCNN backend.")
    if "omnivad" in be.lower() or "firered" in be.lower():
        return ("ok", be, "GET :8760/debug/wake", detail, "")
    if be:
        return ("warn", f"{be} (fallback?)", "GET :8760/debug/wake",
                detail, "")
    return ("warn", "unknown — offline or no telemetry",
            "GET :8760/debug/wake", detail, "")

def _num(v: object, dflt: float = 0.0) -> float:
    """Engine floats arrive as str/None/number; a bad one is the default,
    never a crash in the middle of the sweep."""
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return dflt
    return f if f == f else dflt  # NaN-guard: f != f only for NaN

def _model_roster_rows(stats: dict, processes: dict, *,
                       live: bool = True, resources: bool = True) -> list:
    """Use reported routes; backend selection is not proof of a loaded model."""
    import math

    def mapping(value):
        return value if isinstance(value, dict) else {}

    def measured(value):
        if isinstance(value, bool):
            return 0.0
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return 0.0
        return number if math.isfinite(number) and number >= 0 else 0.0

    gpu = mapping(stats.get("gpu"))
    ports = mapping(stats.get("ports"))
    stream = mapping(stats.get("live_asr"))
    active = live and stream.get("active") is True
    asr_backend, asr_url = speech_route(stats) if live else (stats.get("asr_backend"), stats.get("asr_endpoint"))
    asr_backend = str(asr_backend or "unknown")
    asr_route, asr_local, asr_port = _roster_route(asr_url)
    asr_state = "active" if active else "configured"
    if not live:
        asr_state = "last reported"
    asr_device = "connected" if active and stream.get("connected") is True else "—"
    asr_sub = f"{asr_state} · {asr_route} · model unreported"

    tts_backend = str(stats.get("tts_backend") or "unknown")
    tts_route, tts_local, tts_port = _roster_route(stats.get("tts_endpoint"))
    tts_state = "configured" if live else "last reported"
    tts_sub = f"{tts_state} · {tts_route} · model unreported"

    activity = mapping(stats.get("activity"))
    provider = mapping(activity.get("configured_provider") or activity.get("provider"))
    local = mapping(provider.get("local"))
    llm_name = str(local.get("display_model") or local.get("model") or "Local model unverified")
    context = local.get("context")
    llm_sub = f"{context:,} ctx" if type(context) is int and context > 0 else str(local.get("state") or "unknown")
    if not live:
        llm_sub = f"last reported · {llm_sub}"
    _llm_route, llm_local, llm_port = _roster_route(local.get("base_url"))

    # Process buckets refer to the bundled local services, not every endpoint
    # with the same role. Unattributed bytes stay in the local remainder row.
    definitions = [
        ("asr", f"{asr_backend} ASR", asr_sub, asr_device,
         asr_local and asr_port == 8780 and asr_backend == "service", asr_port),
        ("tts", f"{tts_backend} TTS", tts_sub, "—",
         tts_local and tts_port == 9880 and tts_backend in ("gsv_lite", "gpt_sovits"), tts_port),
        ("llm", llm_name, llm_sub, "online" if live and local.get("state") == "ready" else "—",
         llm_local and llm_port == 8081, llm_port),
    ]
    rows = []
    attributed = 0
    for role, name, sub, device, bundled, port in definitions:
        memory = int(measured(processes.get(role))) if resources and bundled else 0
        if memory:
            device = "gpu"
            attributed += memory
        elif live and resources and bundled and role != "llm" and (
                ports.get(str(port)) is True or ports.get(port) is True) and device == "—":
            device = "port open"
        if not live:
            sub += " · telemetry stale"
        rows.append((role, name, sub, device, f"{memory} M" if memory else "—"))

    used_mb = int(measured(gpu.get("vram_used_gb")) * 1024) if resources else 0
    remainder = max(0, used_mb - attributed)
    if remainder:
        rows.append(("other", "local processes / other", "", "gpu", f"{remainder} M"))
    reserved_mb = int(measured(gpu.get("vram_reserved_gb")) * 1024) if resources else 0
    if reserved_mb:
        rows.append(("driver", "reserved", "", "gpu", f"{reserved_mb} M"))
    return rows

def _c_wake() -> Probe:
    stats = _url("/stats", 8760) or {}
    if stats.get("wake_scoring") == "off" or stats.get("listen_all"):
        return ("ok", "off · FireRed starts turns", "GET :8760/stats",
                "Speaking starts a turn in the selected persona.", "")
    wake = stats.get("wake") or {}
    thr = (wake.get("threshold") or {})
    detail = ("what the wake scorer must beat, per persona, from /stats. "
              "Raise it to ignore more, lower it to wake easier.")
    if thr:
        return ("ok", f"moon {_num(thr.get('moonlight')):.2f} / "
                f"zt {_num(thr.get('zero_two')):.2f}",
                "GET :8760/stats", detail, "")
    return ("warn", "engine offline — unknown", "GET :8760/stats",
            detail, "")

def _c_tui_lag() -> Probe:
    # The TUI process's own loop — a stalled UI loop starves websocket
    # ping replies and kills the ASR session with 1011 while the server is
    # healthy. Snapshot comes from tui4/lag.MONITOR (started in app.on_mount).
    try:
        from ..lag import MONITOR
        s = MONITOR.stats.snapshot()
    except Exception:
        return ("warn", "monitor unavailable", "in-process", "", "")
    mx = s.get("loop_lag_max_ms", 0.0)
    stalls = int(s.get("loop_stalls", 0))
    level = "ok" if mx < 500 else ("warn" if mx < 2000 else "fail")
    age = s.get("last_stall_age_s")
    return (level,
            f"max {mx:.0f}ms · p99 {s.get('loop_lag_p99_ms', 0):.0f}ms"
            + (f" · {stalls} stalls (last {age:.0f}s ago)" if stalls and age is not None else ""),
            "in-process",
            "TUI event-loop wake-up lateness. >500 ms means the UI thread "
            "blocked long enough to starve ASR keepalives; >=5 s stacks land "
            "in ~/.local/state/starlight/tui_loop_lag.log.",
            "")


def _asr_readiness(payload: dict) -> tuple[str, str]:
    state = payload.get("state")
    if state == "ready":
        return ("ok", "ready")
    if state == "error":
        # During expected startup (waiting_vram/loading/etc.) the worker
        # can also be inactive; don't mistake startup for a crashed worker.
        label = ("decoder worker stopped" if payload.get("last_error") == "ASR decoder worker is not running"
                 else "model or readiness check failed")
        return ("fail", label)
    label = {"init": "starting", "waiting_vram": "waiting for GPU memory",
             "loading": "loading model", "warmup": "warming up model",
             "canary": "running decoder self-check"}
    return ("warn", label.get(state, "not ready") if isinstance(state, str) else "not ready")


def _asr_metric(raw, group: str, key: str) -> float | None:
    obj = raw.get(group)
    n = _num(obj.get(key), -1.0) if isinstance(obj, dict) else -1.0
    return n if 0 <= n < float("inf") else None


def _fmt_counter(value: float | None) -> str:
    return "—" if value is None else f"{value:.0f}"


def _c_asr_server() -> Probe:
    """Service backend :8780 readiness + loop lag + stream counters.

    /health/ready carries the 2026-10-18 additions: `streams` (cumulative
    rx/processed/dropped frames, live sessions) and `loop_lag` (the
    server-side LoopLagMonitor). P99 is the row's verdict driver; the
    cumulative stall count is context, not state (a single start-up stall
    must not pin the row amber forever).
    """
    h = _url("/health/ready", 8780, accept_503=True)
    if not isinstance(h, dict):
        if _port_open(8780):
            return ("warn", "listening · readiness unavailable",
                    "GET :8780/health/ready",
                    "The port answers but no readiness telemetry was received. "
                    "This does not establish model load or decoder health.",
                    "starlight-asr")
        return ("fail", "down — enter restarts", "tcp :8780",
                "the ASR service backend is not listening; live STT and "
                "the voice loop's streaming ASR both fall back or fail.",
                "starlight-asr")
    level, label = _asr_readiness(h)
    p99 = _asr_metric(h, "loop_lag", "loop_lag_p99_ms")
    mx = _asr_metric(h, "loop_lag", "loop_lag_max_ms")
    stalls = _asr_metric(h, "loop_lag", "loop_stalls")
    rx = _asr_metric(h, "streams", "rx_frames")
    drop = _asr_metric(h, "streams", "dropped_frames")
    act = _asr_metric(h, "streams", "active")
    fmt = _fmt_counter
    engine = str(h.get("engine") or "").strip().lower()
    engine_bit = f"{engine} · " if engine in ("granite", "parakeet") else ""
    msg = (f"{label} · {engine_bit}lag p99 {fmt(p99)}/max {fmt(mx)}ms · {fmt(stalls)} stalls"
           f" · streams rx {fmt(rx)} drop {fmt(drop)} active {fmt(act)}")
    if level == "ok" and p99 is not None and p99 > 200.0:
        level = "warn"
    detail = ("server event-loop lag (LoopLagMonitor, warn 200ms), stream "
              "counters since service start. drop>0 means the bounded "
              "queue evicted frames (drop-oldest) — expected only under "
              "bursts; recurring drops mean the decoder cannot keep up. "
              "stalls are cumulative since start; p99 is the live signal.")
    return (level, msg, "GET :8780/health/ready", detail, "starlight-asr")


def _c_turn_trace() -> Probe:
    """Last turn's stage summary from the turn_trace JSONL sink.

    Answers "she heard me but nothing happened": a wake with no
    turn_done / missing stages, or a stage stall, is visible per-turn
    without reading the journal. summarize() is the same grouping the
    `python -m engines.voice.turn_trace summarize` CLI prints.
    """
    try:
        from ...turn_trace import summarize
    except Exception:
        return ("warn", "module unavailable", "import", "", "")
    try:
        turns = summarize(last=1)
    except Exception as e:  # never let one bad JSONL line kill the sweep
        return ("warn", f"read failed: {type(e).__name__}", "turns.jsonl",
                "", "")
    if not turns:
        return ("ok", "no turns yet — speak to test",
                "~/.local/state/starlight/turns.jsonl",
                "one JSONL record per stage is written on every turn "
                "(wake → asr_final → llm_done → speech_plan → tts_ready → "
                "play_start → play_end → turn_done). Empty file = no "
                "traced turn since install.",
                "")
    t = turns[-1]
    stages = t.get("stages_ms") or {}
    total = max(stages.values()) if stages else 0.0
    present = t.get("present") or []
    missing = t.get("missing") or []
    stalls = t.get("stalls") or []
    incomplete = "wake" in present and "turn_done" not in present
    level = "warn" if (stalls or incomplete) else "ok"
    msg = f"{t.get('turn', '?')} · {total / 1000:.1f}s · {len(present)} stages"
    if missing:
        msg += f" · no {','.join(missing[:2])}"
    if stalls:
        msg += f" · {stalls[0]}"
    elif incomplete:
        msg += " · still open"
    detail = ("last turn's stage offsets, from the JSONL sink. A turn with "
              "wake but no turn_done was cut short (crash/barge-in); "
              "stalls > 5000ms flag the stage where latency went. Full "
              "list: python -m engines.voice.turn_trace summarize")
    return (level, msg, "~/.local/state/starlight/turns.jsonl", detail, "")


CHECKS: list[tuple[str, Callable[[], Probe]]] = [
    # The kit's order (goal-06): the SERVICES first (asr · llm · the
    # orchestrator · the TTS · the voice engine · its unit), then the
    # checks that read the machine (the vad gate · the thresholds · the
    # mic · the token), then ours. The table sorts by severity first
    # (the card's own subtitle promises "severity first") and the
    # registry breaks the tie — so a row keeps its place between sweeps.
    ("local storage", _c_storage),
    ("memory watcher", _c_memory_watcher),
    ("asr backend", _c_parakeet),
    ("asr stream :8780", _c_asr_server),
    ("llm local :8081", _c_llm_local),
    ("llm router :20128", _c_llm_router),
    ("orchestrator :8771", _c_orchestrator),
    ("sovits TTS :9880", _c_sovits),
    ("voice engine :8760", _c_engine),
    ("voice-loop service", _c_voice_loop),
    ("vad gate", _c_vad_gate),
    ("wake thresholds", _c_wake),
    ("mic capture switch", _c_mic),
    ("HF token", _c_hf_token),
    ("tui loop lag", _c_tui_lag),
    ("turn trace", _c_turn_trace),
]

# ── formatting ────────────────────────────────────────────────────

def _age(s: float) -> str:
    if s < 1:
        return "now"
    if s < 120:
        return f"{s:.0f}s"
    if s < 7200:
        return f"{s / 60:.0f}m"
    return f"{s / 3600:.1f}h"

def _ago(s: float) -> str:
    """'now' reads wrong on its own; 'just now' / '41s ago' do not."""
    return "just now" if s < 1 else _age(s) + " ago"


def _clip(text: str, n: int) -> str:
    """Shorten a cell so the table keeps its shape (… marks the cut)."""
    t = str(text)
    return t if len(t) <= n else t[: max(1, n - 1)] + "…"


# The DataTable's cell padding: a column is its widest cell + 2.
_CELL_PAD = 2


def _checks_widths(rows: list[dict], avail: int) -> dict[str, int]:
    """The checks table's column widths — sized from the CONTENT.

    The kit lets the table size itself: a column is as wide as its
    widest cell, so the reference shows "GET /health/ready" and
    "up · starlight-asr :8780" in full and the columns land exactly
    where the reference has them. Ours clipped every column to a
    budget guessed from the table's width — and on the FIRST paint that
    width is not known yet (the fallback cut the probe to "GET /heal…").

    So: size from the content and clip only what cannot fit — the
    result first, then the probe. The name never clips (a check you
    cannot read is not a check) and the age never clips (it is the
    measurement's own stamp).
    """
    def widest(header: str, values) -> int:
        cells = [len(str(v)) for v in values]
        return max([len(header)] + cells) + _CELL_PAD

    nat = {
        "glyph": widest("", ["●"]),
        "name": widest("check", [r["name"] for r in rows]),
        "result": widest("result", [r["msg"] for r in rows]),
        "probe": widest("probe", [r["src"] for r in rows]),
        "age": widest("age", ["just now"]),
    }
    over = sum(nat.values()) - (avail or 0)
    if avail and over > 0:
        for col, floor in (("result", 12), ("probe", 10)):
            if over <= 0:
                break
            take = min(over, max(0, nat[col] - floor))
            nat[col] -= take
            over -= take
    # the clip width is the column width minus the cell padding
    return {k: max(1, v - _CELL_PAD) for k, v in nat.items()}


def _pnum(k: str) -> int:
    try:
        return int(k)
    except ValueError:
        return 0

def _spark(versions: list[str]) -> str:
    """Per-check verdict history, oldest→newest: · ok  ▲ warn  ✗ fail."""
    ch = {"ok": "·", "warn": "▲", "fail": "✗"}
    return "".join(ch.get(v, "?") for v in versions[-22:]) or "—"

def alert_ts(alerts: list[dict], unit: str) -> float:
    """Newest timestamp of an engine event naming this unit (0.0 = never).

    Named for what it returns — it is a WALL TIMESTAMP, not an age (the
    old `alert_age(..., now)` name took a clock it then ignored, and every
    caller had to subtract anyway). system_monitor keys service faults
    `svc:<unit>`, so the row that owns the unit and the event that names
    it meet on one string — no fuzzy name matching to drift.
    """
    return max((a["ts"] for a in alerts if a.get("key") == f"svc:{unit}"),
               default=0.0)

def reconcile(rows: list[dict], alerts: list[dict], now: float,
              cooldown: float = ALERT_COOLDOWN_S) -> None:
    """Probe vs engine events — the single source of truth, as a pure fn.

    A live fault re-alerts every `cooldown`, therefore:
      probe up + down event INSIDE cooldown → 'flap' (the disagreement is
        the finding; never a silent green)
      probe up + down event PAST  cooldown  → 'recovered' (history, not state)
      probe down                            → no flag: the probe already
        says it, and an event adds nothing anyone can act on.
    """
    for r in rows:
        # reset event-derived flags first: ages change between paints, so
        # a stale flap must be able to decay to recovered, never coexist
        for f in ("flap", "recovered"):
            r.setdefault("flags", set()).discard(f)
        if not r.get("unit") or r["level"] == "fail":
            continue
        ts = alert_ts(alerts, r["unit"])
        if not ts:
            continue
        r["flags"].add("flap" if now - ts <= cooldown else "recovered")

def live_alerts(alerts: list[dict], now: float,
                cooldown: float = ALERT_COOLDOWN_S) -> list[tuple[float, dict]]:
    """(age, event) for events still describing a LIVE fault. Past the
    re-alert cooldown the engine would have shouted again, so silence
    means fixed — printing those is what let the log contradict the
    probes (the F6 headline bug). Unparsable stamps are dropped.
    """
    out: list[tuple[float, dict]] = []
    for a in alerts:
        try:
            age = now - float(a.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if 0 <= age <= cooldown:
            out.append((age, a))
    return out

def _fmt_row(r: dict, now: float, hist: list | None = None) -> str:
    """One check row: glyph + name + verdict + probe-history strip.

    Healthy rows render dim and motionless (research: alarm fatigue —
    only actionable state should shout); the green ◉ still carries the
    ok, so the signal survives a colorless terminal. `hist`
    (oldest→newest verdicts) appends a compact sawtooth — an intermittent
    flapper reads as visible teeth without entering detail mode.
    """
    flap = "flap" in r["flags"]
    lvl = "flap" if flap else r["level"]
    c = COLOR[lvl if lvl in COLOR else "warn"]
    txt = theme.DIM if lvl == "ok" else c
    tag = (f" {WARN} flap" if flap
           else f" {STATUS_GLYPH['idle']} recovered" if "recovered" in r["flags"]
           else "")
    strip = ""
    if hist:
        versions = [v for _t, v in hist][-12:]
        if len(versions) >= 2:
            strip = f"  [{theme.DIM}]{_spark(versions)}[/{theme.DIM}]"
    return (f"  {GLYPH[lvl]}  [{txt}]{r['name']:<23} {r['msg']}{tag}[/{txt}]"
            f"  [{theme.DIM}]{r['src']} · {_ago(now - r['t'])}[/]{strip}")

def _summary(rows: list[dict]) -> str:
    """Banner from row states: 'X ok · Y warn · Z fail', tinted."""
    lv = [r["level"] for r in rows]
    parts = [f"[{theme.HEALTHY}]{lv.count('ok')} ok[/{theme.HEALTHY}]",
             f"[{theme.WAITING}]{lv.count('warn')} warn[/{theme.WAITING}]",
             f"[{theme.FAILED}]{lv.count('fail')} fail[/{theme.FAILED}]"]
    n = sum(1 for r in rows if "flap" in r["flags"])
    if n:
        parts.insert(1, f"[{theme.SOLAR}]{n} flap[/{theme.SOLAR}]")
    return " · ".join(parts)

def telemetry() -> str:
    """/stats ports + /sysmon alerts + /heartbeat — the engine's own view.

    String, not widgets: joins the render (fast, and the page never
    crashes if the engine is mid-restart). Events past the engine's own
    re-alert cooldown are DROPPED: a live fault re-alerts every
    ALERT_COOLDOWN_S, so silence since then means fixed — keeping them
    is what let the log contradict the probes.
    """
    from ..store import STORE
    now = time.time()
    lines: list[str] = []
    stats = STORE.get("stats")
    if stats:
        ports = stats.get("ports") or {}
        if ports:
            cells = "  ".join(
                f"[{theme.HEALTHY}]{p}[/{theme.HEALTHY}]" if up
                else f"[{theme.FAILED}]{p}[/{theme.FAILED}]"
                for p, up in sorted(ports.items(), key=lambda kv: _pnum(kv[0])))
            lines.append(f"  [b]ports[/b]  {cells}")
        gpu = stats.get("gpu") or {}
        if gpu.get("vram_total_gb"):
            lines.append(
                f"  [b]gpu[/b]    {_num(gpu.get('util_pct')):.0f}% util · "
                f"{_num(gpu.get('vram_used_gb')):.1f}/"
                f"{_num(gpu.get('vram_total_gb')):.0f}G VRAM")
        if stats.get("llm_mode"):
            lines.append(f"  [b]llm[/b]    {stats['llm_mode']}")
    mon = STORE.get("sysmon")
    if mon and mon.get("alerts"):
        for age, a in live_alerts(mon["alerts"], now)[-6:]:
            lvl = str(a.get("level", "?"))
            col = (theme.FAILED if lvl.lower() in ("crit", "error", "fail")
                   else theme.WAITING)
            lines.append(f"  [{col}]▲[/{col}] [{theme.DIM}]{lvl:<5}"
                         f"[/{theme.DIM}] [{theme.DIM}]{_age(age)} ago[/]  "
                         f"{a.get('message', '')}")
    hb = STORE.get("heartbeat")
    if hb is not None:
        if hb.get("enabled"):
            beat = str(hb.get("last_state") or hb.get("state") or "alive")
            lines.append(f"  [b]heart[/b]  [{theme.MOONLIGHT}]♥ {beat}"
                         f"[/{theme.MOONLIGHT}]")
        else:
            lines.append(f"  [b]heart[/b]  [{theme.DIM}]— disabled"
                         f"[/{theme.DIM}]")
    if not lines:
        return (f"  [{theme.DIM}]engine offline — no telemetry"
                f"[/{theme.DIM}]")
    return "\n".join(lines)

class DoctorPage(VerticalScroll):
    """F6 — r re-run · enter restart · w watch · d detail · x report.

    Scrollable since the realtime-UX pass: the report had no scroll
    container, so anything past the terminal height (watch mode + LOG +
    notes on a 24-row box) simply clipped with no way to reach it.
    row up/down stays bound to the cursor; ⇞/⇟/Home/End scroll.
    """
    can_focus = True

    BINDINGS = [
        ("r", "recheck", "re-run"),
        ("up", "move(-1)", "up"),
        ("down", "move(1)", "down"),
        ("enter", "fix", "restart"),
        ("w", "watch", "Pause or resume checks"),
        ("d", "detail", "detail"),
        ("x", "report", "report"),
        ("escape", "back", "back"),
    ]

    def compose(self) -> ComposeResult:
        yield DoctorHero(id="doc-hero")
        with card("Needs attention", "", classes="issue", id="issue"):
            yield IssueCard(id="issue-card")
        with Horizontal(id="doc-main"):
            with card("Checks", "severity first · r re-run · w watch",
                      id="checks-card"):
                yield DataTable(id="checks", cursor_type="row")
            with Vertical(id="doc-side"):
                with card("Memory pressure", "Recent samples",
                          id="trend-card"):
                    yield KV([], key_width=5, id="ram-kv")
                    yield Sparkline([], id="ram-spark", summary_function=max)
                    yield KV([], key_width=5, id="swap-kv")
                    yield Sparkline([], id="swap-spark", summary_function=max)
                with card("Ports", "", id="ports-card"):
                    yield PortGrid(id="port-grid")
        # the two extra diagnostics sit BELOW the kit's two-column frame —
        # nested inside #doc-main they squeezed the Checks table (its
        # probe/age columns vanished) and overlapped each other
        from ..voice_diagnostics import VoiceTimingPanel
        timing = VoiceTimingPanel(id="doctor-voice-diagnostics")
        timing.display = os.environ.get("TUI4_FROZEN") != "1"
        yield timing
        with Horizontal(id="doc-extra"):
            with card("Turn latency", "end-to-end · p50 · p95",
                      id="latency-card"):
                yield LatencyHistogram(id="latency-hist")
            with card("Incidents", "newest first", id="incident-card"):
                yield IncidentTimeline(id="incident-timeline")
            with card("Models", "GPU allocation",
                      id="models-card"):
                yield ModelRoster(id="model-roster")

    def _body(self) -> Static:
        return self.query_one("#doctor-body", Static)

    def _set_body(self, text: str) -> None:
        """UI-thread body update (worker sweeps post through this)."""
        with contextlib.suppress(Exception):
            self.query_one("#doctor-body", Static).update(text)

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._rows: list[dict] = []        # severity-ordered painted view
        self._cursor = 0                   # selection into _rows
        self._navigated = False
        self._detail = False
        self._watch = True
        self._paused_at = 0.
        self._hist: dict[str, list[tuple[float, str]]] = {}  # verdict history
        self._alerts: list[dict] = []
        self._units: dict[str, bool] = {}  # unit → installed on this box
        self._flash = ""
        self._text = ""
        self._ram_hist: deque = deque(maxlen=60)   # ram % over time
        self._swap_hist: deque = deque(maxlen=60)
        self._sweeping = False
        self._refresh_pending = False
        self._last_sweep_at = time.monotonic()
        self._complete_since: float | None = None
        self._changed_at = 0.

    # ── lifecycle ─────────────────────────────────────────────────
    def on_mount(self) -> None:
        # The page owns navigation and the confirmed restart action. A
        # DataTable cursor must never point at a different service.
        self.query_one("#checks", DataTable).can_focus = False
        if os.environ.get("TUI4_FROZEN") == "1":
            # the canned verdict set (the live sweep is skipped in the
            # frozen golden). Painted again on show, when the app's theme
            # is set — a table built at mount time bakes the default
            # theme's colours.
            self._commit(self._canned_rows())

    def _canned_rows(self) -> list[dict]:
        """The sweep's verdict set, frozen (13 checks, one needs attention)."""
        raw = [
            ("local storage", "warn", "92% used · 16 GiB free", "home filesystem"),
            ("memory watcher", "ok", "waiting for idle", "GET /health"),
            ("asr backend", "ok", "up · starlight-asr :8780",
             "GET /health/ready"),
            ("llm local :8081", "ok", "up", "tcp :8081"),
            ("llm router :20128", "ok", "up", "tcp :20128"),
            ("orchestrator :8771", "ok", "up", "GET /status"),
            ("sovits TTS :9880", "ok", "up", "tcp :9880"),
            ("voice engine :8760", "ok", "running", "GET /health"),
            ("voice-loop service", "ok", "active", "systemctl is-active"),
            ("vad gate", "ok", "FireRed · omnivad/NCNN", "GET /debug/wake"),
            ("wake thresholds", "standby", "direct listening", "GET /stats"),
            ("mic capture switch", "ok", "capture on", "amixer Capture"),
            ("HF token", "ok", "present", "stat ~/.hf_token"),
        ]
        now = time.time()
        impact = "Check disk use before downloading new models or recording more audio."
        return [{"name": n, "level": lvl, "msg": msg, "src": src,
                 "detail": impact if n == "local storage" else "",
                 "unit": "", "restarts": 0,
                 "flags": set(), "t": now}
                for n, lvl, msg, src in raw]

    def on_show(self) -> None:
        # P15: TUI4_FROZEN=1 (snapshot gate) skips the live sweep — its
        # progressive "checking i/n" render is timing-dependent by design.
        if os.environ.get("TUI4_FROZEN") == "1":
            # the canned verdict set, painted when the page is SHOWN (the
            # app's theme is set by then, so the table carries the right
            # colours — a table built at mount time bakes the default
            # theme's colours instead).
            self._commit(self._canned_rows())
            return
        # Display the latest cached full sweep immediately; the actual
        # row timestamps still show its age. Start one new sweep on show.
        if self._rows:
            self._paint()
        self.recheck()

    def on_hide(self) -> None:
        self._watch = True  # Pausing applies only to the current visit.

    def on_resize(self) -> None:
        if self.is_mounted and self.display and self._rows:
            self.call_after_refresh(self._fit_columns)

    def _fit_columns(self):
        if self.display and self._rows and self.is_mounted:
            table = self.query_one("#checks", DataTable)
            if table.size.width != getattr(self, "_table_width", None):
                self._paint_table(table, pal(self.app), time.time())

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id != "checks":
            return
        event.stop()
        for index, row in enumerate(self._rows):
            if row["name"] == event.row_key.value:
                self._cursor = index
                self._navigated = True
                self._paint()
                self.focus()
                break

    def _visible(self) -> bool:
        return (self.is_attached and self.display and self.app.screen is self.screen
                and all(parent.display for parent in self.ancestors))

    def tick_refresh(self) -> None:
        """Keep visible diagnostics live, but back off expensive hidden sweeps.

        The shared store still collects live engine health independently.
        A hidden sweep updates cached verdicts, never hidden widgets.
        """
        if os.environ.get("TUI4_FROZEN") == "1":
            return
        if not self._watch:
            if self._visible():
                self._paint()  # Age existing observations even while paused.
            return
        if not self._visible() and time.monotonic()-self._last_sweep_at < HIDDEN_REFRESH_S:
            return
        self.recheck()

    def recheck(self, *, after_current=False) -> None:
        # All scheduling/claiming happens on the UI thread, before creating
        # the worker. Manual refresh, watch, show and cadence share one slot.
        if self._sweeping:
            if after_current:
                self._refresh_pending = True
            return
        self._sweeping = True
        self._last_sweep_at = time.monotonic()
        try:
            self._recheck_worker()
        except Exception:
            self._sweeping = False
            raise

    def services_changed(self) -> None:
        # A sweep started before the operation finished cannot certify
        # the new state, even if a slow probe is delivered afterwards.
        self._changed_at = time.monotonic()
        if os.environ.get("TUI4_FROZEN") != "1" and (self.display or self._sweeping):
            self.recheck(after_current=True)

    @work(thread=True, exclusive=False, group="doctor")
    def _recheck_worker(self) -> None:
        try:
            self._sweep()
        finally:
            call_ui(self.app, self._sweep_done)

    def _sweep_done(self) -> None:
        self._sweeping = False
        pending, self._refresh_pending = self._refresh_pending, False
        if pending and self.is_attached:
            self.recheck()

    def _sweep(self) -> None:
        rows: list[dict] = []
        # the probes run CONCURRENTLY: a serial sweep took as long as the
        # sum of every timeout (30-60 s when a service is half up), the
        # page sat empty for all of it. Parallel: the sweep costs the
        # slowest probe, not the sum.
        intent = live_power()
        stats = (STORE.get("stats") or {}) if STORE.get("core_up") and STORE.sample_age("stats") <= 6 else {}
        status = (_url("/power/status", 8760, 5.0)
                  if False in (intent.get("components") or {}).values() else None)

        def _probe(item):
            name, fn = item
            try:
                result = _alternate_probe(name, stats) or _standby_probe(name, status)
                if not result:
                    result = fn(stats) if fn is _c_parakeet else fn()
                level, msg, src, detail, unit = result
            except Exception as e:   # one crashing probe must not kill the sweep
                return {"name": name, "level": "warn",
                        "msg": f"probe failed: {type(e).__name__}",
                        "src": name, "detail": "", "unit": "",
                        "restarts": 0, "flags": set(), "t": time.time()}
            return {"name": name, "level": level if level in SEV else "warn",
                    "msg": msg, "src": src, "detail": detail, "unit": unit,
                    "restarts": 0, "flags": set(), "t": time.time()}

        rows = []
        last_publish = None
        with ThreadPoolExecutor(max_workers=len(CHECKS)) as pool:
            futures = [pool.submit(_probe, item) for item in CHECKS]
            for fut in as_completed(futures):
                rows.append(fut.result())
                # At most one progressive repaint per 250 ms; always publish
                # the final result. Only immutable snapshots cross threads.
                now = time.monotonic()
                if len(rows)<len(futures) and (last_publish is None or now-last_publish>=PARTIAL_PAINT_INTERVAL_S):
                    call_ui(self.app, self._commit, [dict(r, flags=set(r["flags"])) for r in rows], partial=True)
                    last_publish = now
        alerts = self._sysmon_alerts()
        units = {u: self._unit_exists(u) for u in sorted(
            {r["unit"] for r in rows if r["unit"]} - set(self._units))}
        call_ui(self.app, self._commit_final, rows, alerts, units)

    def _commit_final(self, rows, alerts, units) -> None:
        if self._last_sweep_at < max(self._changed_at, self._paused_at):
            return
        # Verdict/history/cache mutation belongs to the UI thread.
        self._alerts = alerts
        self._units.update(units)
        self._reconcile(rows)
        now = time.time()
        for r in rows:
            h = self._hist.setdefault(r["name"], [])
            h.append((now, r["level"]))
            del h[:-40]
        self._commit(rows)

    def _commit(self, rows: list[dict], *, partial=False) -> None:
        visible = self._visible() or os.environ.get("TUI4_FROZEN") == "1"
        # Progressively fill an empty screen. Once we have a full sweep,
        # replacing it with the fastest probe would briefly hide warnings
        # and move a selected row to a different service every five seconds.
        if partial and (not visible or self._complete_since is not None
                        or self._last_sweep_at < max(self._changed_at, self._paused_at)):
            return
        if not partial:
            self._complete_since = self._last_sweep_at
        # severity order (P5); the selected row keeps its name across re-runs
        # Keep a user's selection. The first probe to finish is not a
        # selection and must not displace a later, higher severity issue.
        sel = self._rows[self._cursor]["name"] if self._rows and self._navigated else ""
        order = {name: i for i, (name, _fn) in enumerate(CHECKS)}
        rows.sort(key=lambda r: (SEV[r["level"]],
                                 order.get(r["name"], 99), r["name"]))
        self._rows = rows
        self._cursor = next((i for i, r in enumerate(rows)
                             if r["name"] == sel), 0)
        if visible:
            self._paint()

    # ── single source of truth ────────────────────────────────────
    def _sysmon_alerts(self) -> list[dict]:
        from ..store import STORE
        out: list[dict] = []
        for a in (STORE.get("sysmon") or {}).get("alerts") or []:
            try:
                out.append({"key": str(a.get("key", "")),
                            "ts": float(a.get("ts") or 0)})
            except (TypeError, ValueError):
                continue
        return out

    def _reconcile(self, rows: list[dict]) -> None:
        reconcile(rows, self._alerts, time.time())

    @staticmethod
    def _unit_exists(unit: str) -> bool:
        try:
            r = subprocess.run(
                ["systemctl", "--user", "list-unit-files",
                 unit + ".service", "--no-legend"],
                capture_output=True, text=True, timeout=3)
            return bool(r.stdout.strip())
        except Exception:
            return False

    def _flips(self, name: str) -> int:
        """Verdict changes inside the last 5 minutes (watch history)."""
        now = time.time()
        seq = [v for t, v in self._hist.get(name, []) if now - t <= 300]
        return sum(1 for i in range(1, len(seq)) if seq[i] != seq[i - 1])

    # ── paint ─────────────────────────────────────────────────────
    def refresh_theme(self) -> None:
        """Re-commit the rows on the current theme.

        The checks table's cells BAKE their colours (a Rich Text with an
        absolute hex), so a theme change repaints the widget but not the
        cells: the table kept the night palette on the dawn theme —
        near-white text on a white card, i.e. invisible.
        """
        if self._visible() or os.environ.get("TUI4_FROZEN") == "1":
            with contextlib.suppress(Exception):
                self._paint()

    def _paint_table(self, table: DataTable, p: dict, now: float) -> None:
        # Textual's auto-width columns remember the widest previous value.
        # Rebuild columns only when the shape or displayed data changes.
        self._table_width = table.size.width
        avail = max(1, self._table_width - 1)
        cols = ["", "check", "result"]
        if avail >= 78:
            cols.append("probe")
        if avail >= 57:
            cols.append("age")
        widths = _checks_widths(self._rows, avail)
        if "probe" not in cols:
            widths["name"] = min(widths["name"], max(8, (avail - 8) // 2))
            widths["result"] = max(6, avail - widths["name"] - (18 if "age" in cols else 7))
        data = []
        for row in self._rows:
            lvl = "warn" if "flap" in row["flags"] else row["level"]
            glyph, key = STATUS[_STATUS_OF.get(lvl, "down")]
            values = {"": (glyph, key), "check": (_clip(row["name"], widths["name"]), "text"),
                      "result": (_clip(row["msg"], widths["result"]), "text" if lvl == "ok" else key),
                      "probe": (_clip(row["src"], widths["probe"]), "faint"),
                      "age": (_ago(now - row["t"]), "faint")}
            data.append((row["name"], tuple(values[col] for col in cols)))
        signature = (self.app.theme, cols, data)
        if signature != getattr(self, "_table_signature", None):
            table.clear(columns=True)
            table.add_columns(*cols)
            for name, cells in data:
                table.add_row(*(Text(value, style=p[role]) for value, role in cells), key=name)
            self._table_signature = signature
        table.move_cursor(row=self._cursor, animate=False)

    def _paint(self) -> None:
        """Kit frame: hero · issue card · checks table · side column."""
        p = pal(self.app)
        if not self._rows:
            return
        self._reconcile(self._rows)   # ages grow between sweeps too
        now = time.time()
        # ── hero: counts + one glyph per check (severity order) ──
        hero_rows = []
        for r in self._rows:
            lvl = "warn" if "flap" in r["flags"] else r["level"]
            st = _STATUS_OF.get(lvl, "down")
            # (status, palette key, glyph) — the glyph carries its own
            # colour (● mint · ▲ amber · ✕ rose · ○ faint), like the kit.
            hero_rows.append((st, STATUS[st][1], STATUS[st][0]))
        with contextlib.suppress(Exception):
            self.query_one("#doc-hero", DoctorHero).set_rows(hero_rows)
        self._paint_table(self.query_one("#checks", DataTable), p, now)
        # ── issue card: the SELECTED row (the top issue by default) ──
        r = self._rows[min(self._cursor, len(self._rows) - 1)]
        lvl = "warn" if "flap" in r["flags"] else r["level"]
        st = _STATUS_OF.get(lvl, "down")
        glyph = STATUS[st][0]
        # rows that actually need a human
        issues = [x for x in self._rows
                  if x["level"] in ("warn", "fail") or "flap" in x["flags"]]
        if self._complete_since is None and not issues and not self._navigated:
            gc = self.query_one("#issue")
            gc.remove_class("issue-ok")
            gc.border_title = "Checking services"
            self.query_one("#issue-card", IssueCard).set_issue(
                "Waiting for remaining checks", f"{len(self._rows)} of {len(CHECKS)} returned",
                "", [("d", "detail")])
            return self._finish_paint(p, now, r)
        if st in ("ok", "standby") and not issues and not self._navigated and not self._detail:
            # nothing is wrong — say so plainly instead of naming a
            # healthy service under "Needs attention"
            with contextlib.suppress(Exception):
                gc = self.query_one("#issue")
                gc.add_class("issue-ok")
                gc.border_title = "Current checks passed"
                self.query_one("#issue-card", IssueCard).set_issue(
                    "No current failures", f"{len(self._rows)} checks · swept "
                       f"{_ago(now - r['t'])}", "Earlier warnings remain listed in Incidents.",
                    [("r", "re-run"), ("d", "detail")])
            return self._finish_paint(p, now, r)
        with contextlib.suppress(Exception):
            gc = self.query_one("#issue")
            gc.set_class(lvl not in ("warn", "fail"), "issue-ok")
            gc.border_title = "Needs attention" if lvl in ("warn", "fail") else "Selected check"
        title = f"{glyph} {r['name']}  ·  {r['msg']}"
        detail = f"{r['src']} · {_ago(now - r['t'])}"
        if r.get("unit"):
            restarts = int(r.get("restarts") or 0)
            if restarts:
                detail += f" · {restarts} restarts in 1 h"
        impact = r.get("detail") or ""
        if self._detail:
            hist = [v for _t, v in self._hist.get(r["name"], [])]
            impact = (impact + "\n" if impact else "") + (
                f"history {_spark(hist)} · flips {self._flips(r['name'])} ≤5m")
        actions = []
        if r.get("unit") and lvl != "standby":
            unit = r["unit"]
            if self._units.get(unit) and self._restart_current(r):
                actions.append(("enter", f"restart {unit}"))
        actions.append(("d", "less" if self._detail else "detail"))
        if self._detail or len(actions) == 1:
            actions.append(("r", "re-run"))
        if self.app.has_class("short") and not self._detail:
            impact = ""
        with contextlib.suppress(Exception):
            self.query_one("#issue-card", IssueCard).set_issue(
                title, detail, impact, actions)
        return self._finish_paint(p, now, r)

    def _finish_paint(self, p: dict, now: float, r: dict) -> None:
        """The side column, the watch flash and the text export."""
        # the kit's issue card carries NO subtitle — the hero holds the
        # tally (one fact, one place)
        # ── side column: memory pressure + ports ──
        self._paint_pressure(p)
        self._paint_latency()
        self._paint_incidents()
        self._paint_models()
        self._paint_ports(p)
        subtitle = "↑↓ select · D detail · PgDn more"
        if not self._watch:
            subtitle = "Checks paused · R once · W resume"
        self.query_one("#checks-card").border_subtitle = subtitle
        if self._flash:
            self.app.flash(self._flash)
            self._flash = ""
        # the text export keeps the whole diagnosis in one string
        self._text = "\n".join(
            [f"{r['name']}: {r['msg']} ({r['src']})" for r in self._rows]
            + [telemetry()])

    def _paint_pressure(self, p: dict) -> None:
        """One point per fresh system sample. A repaint is not a measurement."""
        payload = STORE.get("doctor") or {}
        snapshot = (STORE.get("sysmon") or {}).get("snapshot") or {}
        captured = snapshot.get("ts")
        age = STORE.age("sysmon")
        if isinstance(captured, (int, float)):
            age = max(age, time.time() - captured)
        # The system monitor samples every 20 s, independently of the
        # UI's 4 s poll. Leave room for one late poll and sweep.
        fresh = age <= 32 and STORE.get("core_up") is not False
        stamp = captured or STORE.metric("sysmon").t
        new = fresh and stamp != getattr(self, "_pressure_stamp", None)
        self._pressure_stamp = stamp if fresh else None
        for key, history, limit in (("ram", self._ram_hist, 80), ("swap", self._swap_hist, 70)):
            value = payload.get(key, snapshot.get(key + "_pct") if fresh else None)
            if not fresh and not payload:
                history.clear()
            measured = type(value) in (int, float) and 0 <= value <= 100
            if new and measured:
                history.append(value)
            trend = payload.get(key + "_trend") or list(history)[-40:]
            label = f"{value:.0f}%" if measured else "—"
            color = "amber" if measured and value >= limit else "text"
            self.query_one(f"#{key}-kv", KV).set_rows([(key, Text(label, style=p[color]))])
            self.query_one(f"#{key}-spark", Sparkline).data = trend if measured and len(trend) > 1 else []
        self.query_one("#trend-card").border_subtitle = (
            "Recent samples" if payload else _ago(age) if fresh else "Awaiting fresh data")

    def _paint_latency(self) -> None:
        """Keep audio-only diagnostics separate from the generic turn history."""
        with contextlib.suppress(Exception):
            timing = self.query_one("#doctor-voice-diagnostics")
            timing.refresh_reading()
        try:
            hist = self.query_one("#latency-hist", LatencyHistogram)
        except Exception:
            return
        values = widgets.turn_totals(STORE.get("turns"))
        if not values:
            evs = (STORE.get("events") or {}).get("events") or []
            for e in evs:
                if not isinstance(e, dict) or e.get("event") != "VoiceLoopComplete":
                    continue
                data = e.get("data")
                lat = data.get("latency") if isinstance(data, dict) else None
                if widgets.valid_ms(lat):
                    values.append(float(lat) * 1000)
        hist.set_values(values)

    def _paint_incidents(self) -> None:
        """The incident timeline — the sysmon alerts + the error events."""
        try:
            tl = self.query_one("#incident-timeline", IncidentTimeline)
        except Exception:
            return
        from ..voice_diagnostics import alerts as voice_alerts, cached_payload
        incidents = []

        def add(ts, kind, name, message):
            stamp = _num(ts, 0)
            if not 0 < stamp < 253402214400:
                stamp = 0
            incidents.append((stamp, kind, str(name), str(message)))

        for row in voice_alerts(cached_payload()):
            if row.level in ("warn", "error"):
                add(row.ts, "down" if row.level == "error" else "warn", "voice", row.message)
        for alert in list(STORE.get("sysmon_alerts") or [])[-40:]:
            if isinstance(alert, dict):
                level = str(alert.get("level") or "warn").lower()
                kind = "down" if level in ("crit", "critical", "error", "fail") else "warn"
                add(alert.get("ts"), kind, alert.get("key") or "system", alert.get("message") or "")
        for event in ((STORE.get("events") or {}).get("events") or [])[-40:]:
            if not isinstance(event, dict):
                continue
            name = str(event.get("event") or "")
            data = event.get("data")
            if name.endswith("Error"):
                add(event.get("timestamp"), "down", name.removesuffix("Error"),
                    (data.get("error") if isinstance(data, dict) else None) or "failed")
        # Sort by wall time before formatting, including across midnight. A
        # repeated disk warning should not crowd out a new voice failure.
        items = []
        seen = set()
        for stamp, kind, name, message in sorted(incidents, key=lambda e: -e[0]):
            if (kind, name, message) in seen:
                continue
            seen.add((kind, name, message))
            at = time.strftime("%H:%M", time.localtime(stamp)) if stamp else "--:--"
            items.append((at, kind, name, message))
            if len(items) == 8:
                break
        tl.set_items(items)

    def _paint_models(self) -> None:
        from ..store import STORE
        import math
        try:
            roster = self.query_one("#model-roster", ModelRoster)
        except Exception:
            return
        stats = STORE.get("stats") or {}
        if not isinstance(stats, dict):
            stats = {}
        gpu = stats.get("gpu") or {}
        if not isinstance(gpu, dict):
            gpu = {}

        live = STORE.get("core_up") is True and STORE.sample_age("stats") <= 6
        resource_age = _num(gpu.get("sample_age_s", stats.get("resource_age_s")), float("inf"))
        resources = (live and math.isfinite(resource_age) and resource_age >= 0
                     and STORE.sample_age("stats") + resource_age <= 6)
        split = STORE.get("gpu_processes") or {}
        if not isinstance(split, dict):
            split = {}
        split_fresh = resources and STORE.age("gpu_processes") <= 6
        if "sampled_at" in split:
            sampled = _num(split.get("sampled_at"), float("nan"))
            split_fresh = split_fresh and math.isfinite(sampled) and 0 <= time.time() - sampled <= 6
        try:
            # The voice engine supplies NVML buckets inside the GPU sample.
            # Trust them on the same freshness boundary as the total, never
            # mix a stale split from an older poll with a live total.
            if resources and "parts" in gpu:
                processes = dict(gpu.get("parts") or [])
            else:
                processes = dict(split.get("parts") or []) if split_fresh else {}
        except (TypeError, ValueError):
            processes = {}

        total = _num(gpu.get("vram_total_gb"), 0) if resources else 0
        used = _num(gpu.get("vram_used_gb"), 0) if resources else 0
        total = total if math.isfinite(total) and total >= 0 else 0
        used = used if math.isfinite(used) and used >= 0 else 0
        roster.set_rows(_model_roster_rows(stats, processes, live=live, resources=resources), total)
        roster.measured_used_gb = used if total else None
        free = _num(gpu.get("vram_free_gb"), float("nan"))
        roster.measured_free_gb = free if resources and math.isfinite(free) and free >= 0 else None
        roster.refresh()

    def _paint_ports(self, p: dict) -> None:
        """The engine's own port map, as the kit grid."""
        from ..store import STORE, service_port_state
        stats = STORE.get("stats") or {}
        ports = stats.get("ports") or {}
        grid = []
        fresh = STORE.get("core_up") is True and STORE.sample_age("stats") <= 6
        if fresh and isinstance(ports, dict):
            observed = {int(k) for k in ports if str(k).isascii() and str(k).isdigit()
                        and len(str(k)) <= 5 and 0 < int(k) < 65536}
            grid = [(port, service_port_state(stats, port)) for port in sorted(observed)]
        with contextlib.suppress(Exception):
            self.query_one("#port-grid", PortGrid).set_ports(grid)

    def _cascade_note(self) -> str:
        """Root cause, only when it is actually the cause (P5)."""
        by = {r["name"]: r for r in self._rows}
        if by.get("voice engine :8760", {}).get("level") == "fail":
            return (f"[{theme.WAITING}]⚠ root cause — engine :8760 is down, "
                    f"so every downstream read is unreliable[/]")
        if by.get("orchestrator :8771", {}).get("level") != "ok":
            return (f"[{theme.DIM}]bus :8771 down → holo-deck/web HUD go "
                    f"blind. Voice loop is unaffected (no Requires= on it) "
                    f"and serves its own /events.[/]")
        return ""

    def _triad_note(self) -> str:
        """Header agreement, verified in-render (the F2–F6 recurring bug).

        The topbar triad is the app's 5s cache of core/asr/tts; these rows
        are fresh probes. If they disagree, SAY SO with both sources —
        never let two greens quietly mean different things.
        """
        st = getattr(self.app, "_last_triad", None)
        if not st:
            return ""
        by = {r["name"]: r.get("level") for r in self._rows}
        mine = {"core": by.get("voice engine :8760") == "ok",
                "asr": by.get("asr backend") == "ok",
                "tts": by.get("sovits TTS :9880") == "ok"}
        bad = sorted(k for k in st if k in mine and st[k] is not None and st[k] != mine[k])
        if not bad:
            return ""
        return (f"[{theme.WAITING}]⚠ header triad disagrees on "
                f"{' '.join(bad)} — header = 5s cache, rows = fresh "
                f"probes[/]")

    # ── actions ───────────────────────────────────────────────────
    def action_recheck(self) -> None:
        self.recheck(after_current=not self._watch)

    def action_move(self, step: int) -> None:
        if self._rows:
            self._navigated = True
            self._cursor = max(0, min(len(self._rows) - 1,
                                      self._cursor + step))
            self._paint()
            self.scroll_home(animate=False)

    def action_detail(self) -> None:
        self._detail = not self._detail
        self._paint()
        self.scroll_home(animate=False)

    def action_back(self) -> None:
        # esc SWITCHES pages (the old on_key contract), it doesn't focus a
        # widget — focusing would leave the doctor on screen.
        cast("StarlightApp", self.app).action_page("dash")

    def action_watch(self) -> None:
        # The app's five-second tick owns the cadence. A second timer here
        # used to duplicate sweeps, and stopping it left the first running.
        self._watch = not self._watch
        if not self._watch:
            self._paused_at = time.monotonic()
        self._flash = "Automatic checks resumed" if self._watch else "Automatic checks paused"
        self.app._refresh_context()
        self._paint()
        if self._watch and os.environ.get("TUI4_FROZEN") != "1":
            self.recheck(after_current=self._last_sweep_at < self._paused_at)

    def action_report(self) -> None:
        if not self._rows:
            self.app.flash("Waiting for diagnostics · R to refresh")
            return
        try:
            plain = re.sub(r"\[/?[a-z#0-9 ._\-]*\]", "", self._text)
            path = write_report("doctor-report.md",
                                f"# Starlight diagnostics · {time.strftime('%F %T')}\n\n"
                                f"```\n{plain}\n```\n")
            self._flash = f"report → {path}"
        except OSError as e:
            self._flash = f"report failed: {e}"
        self._paint()

    def _restart_current(self, row: dict) -> bool:
        if (service_busy(self.app) or self._complete_since is None
                or self._complete_since < self._changed_at
                or not 0 <= time.time() - row["t"] <= 12):
            return False
        intent = live_power()
        key = _MANAGED_CHECKS.get(row["name"])
        if key:
            if (intent.get("components") or {}).get(key) is not True:
                return False
            stats = STORE.get("stats") or {}
            if _alternate_probe(row["name"], stats):
                return False
            if key == "stt":
                target = {"service": "starlight-asr", "legacy": "parakeet-asr"}
                if target.get(stats.get("asr_backend")) != row["unit"]:
                    return False
        return not intent.get("transitioning")

    def action_fix(self) -> None:
        if not self._rows:
            return
        from .workers import ConfirmScreen
        if isinstance(self.app.screen, ConfirmScreen):
            return
        if service_busy(self.app):
            self.app.flash("A service change is in progress")
            return
        r = self._rows[self._cursor]
        unit = r["unit"]
        if r["level"] == "standby":
            self.app.flash("Standby · use F11 for power or F3 for services")
            return
        if not unit or self._units.get(unit) is False:
            self._flash = f"{r['name']} — nothing to restart here"
            self._paint()
            return
        if not self._units.get(unit) or not self._restart_current(r):
            self.app.flash("Service state unconfirmed · R to refresh")
            return
        expected = (r["name"], unit, r["level"])
        self._navigated = True

        def cb(result: bool | None) -> None:
            if not result:
                return
            current = self._rows[self._cursor] if self._rows else None
            if (not current or (current["name"], current["unit"], current["level"]) != expected
                    or not self._units.get(unit) or not self._restart_current(current)):
                self.app.flash("Service changed or check expired · R to refresh")
                return
            self.app._unit_pending = True
            self._restart(unit)

        self.app.push_screen(ConfirmScreen(unit, "restart"), cb)

    @work(thread=True, group="unit-control", exit_on_error=False)
    def _restart(self, unit: str) -> None:
        try:
            p = subprocess.run(["systemctl", "--user", "restart",
                                unit + ".service"],
                               capture_output=True, text=True, timeout=20)
            message = f"Restart {unit} accepted · checking state"
            if p.returncode:
                message = f"Restart {unit} failed · exit {p.returncode}"
        except Exception as e:
            message = f"Restart {unit} unconfirmed · {type(e).__name__}"
        call_ui(self.app, self.app.service_finished, message)
