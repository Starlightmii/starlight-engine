"""F6 Doctor — diagnose "she's ignoring you": real checks, no mocks.

Checks (each → OK / WARN / FAIL glyph pair per §R3.4):
  engine :8760 /health       voice loop service        capture device switch
  vad gate (FireRed)         parakeet ASR :8765        sovits TTS :9880
  pocket TTS :9890           orchestrator :8771        HF token / wake thr

§10.2: the full sweep takes ~3s → recheck renders progressively
("checking k/n — name") after every probe; no hanging blank screen.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.request

from textual import work
from textual.widgets import Static

from .. import theme
from ..theme import STATUS_GLYPH

OK, WARN, FAIL = (STATUS_GLYPH["ok"], STATUS_GLYPH["warn"],
                  STATUS_GLYPH["err"])
# glyph → level → tint; an unexpected glyph reads as warn, never crashes
LEVEL = {OK: "ok", WARN: "warn", FAIL: "fail"}
COLOR = {"ok": theme.HEALTHY, "warn": theme.WAITING, "fail": theme.FAILED}


def _row(g: str, nm: str, d: str) -> str:
    """One check row: glyph + name/detail tinted by its level."""
    c = COLOR[LEVEL.get(g, "warn")]
    return f"  {g}  [{c}]{nm:<24} {d}[/{c}]"


def _port_open(port: int, host: str = "127.0.0.1", t: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=t):
            return True
    except OSError:
        return False


def _url(path: str, port: int, timeout: float = 2.0):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}",
                                    timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None


def _svc_active(unit: str) -> bool:
    # 2s cap: systemctl can hang on a hung unit (stopping state) — the
    # doctor sweep must never wait on it (test flake 1/6 root cause).
    try:
        r = subprocess.run(["systemctl", "--user", "is-active", unit],
                           capture_output=True, text=True, timeout=2)
        return r.stdout.strip() == "active"
    except Exception:
        return False


def _c_engine() -> tuple[str, str]:
    h = _url("/health", 8760)
    return (OK if h else FAIL, "running" if h else
            "down — systemctl --user start starlight-voice-loop")


def _c_voice_loop() -> tuple[str, str]:
    on = _svc_active("starlight-voice-loop")
    return (OK if on else WARN, "active" if on else "inactive")


def _c_mic() -> tuple[str, str]:
    try:
        ctl = subprocess.run(["amixer", "-c", "0", "sget", "Capture"],
                             capture_output=True, text=True,
                             timeout=3).stdout
        cap = "on" if "[on]" in ctl else ("off" if ctl else "?")
    except Exception:
        cap = "?"
    return (OK if cap == "on" else WARN, f"capture {cap}")


def _c_parakeet() -> tuple[str, str]:
    # health via the HTTP admin port :8766 — a raw probe of the WS port
    # :8765 makes the ASR server log "opening handshake failed" per poll
    p = _url("/health", 8766)
    return (OK if p else WARN,
            "up" if p else "down (ASR offline — voice loop degraded)")


def _c_sovits() -> tuple[str, str]:
    up = _port_open(9880)
    return (OK if up else WARN, "up" if up else "down")


def _c_pocket() -> tuple[str, str]:
    up = _port_open(9890)
    return (OK if up else WARN, "up" if up else "down")


def _c_orchestrator() -> tuple[str, str]:
    st = _url("/status", 8771)
    return (OK if st else WARN, "up" if st else "down")


def _c_hf_token() -> tuple[str, str]:
    have = os.path.exists(os.path.expanduser("~/.hf_token"))
    return (OK if have else WARN, "present" if have else "missing")


def _c_wake() -> tuple[str, str]:
    wake = ((_url("/stats", 8760) or {}).get("wake") or {})
    thr = (wake.get("threshold") or {})
    if thr:
        return (OK, f"moon {float(thr.get('moonlight', 0)):.2f} / "
                    f"zt {float(thr.get('zero_two', 0)):.2f}")
    return (WARN, "engine offline — unknown")


def _c_vad_gate() -> tuple[str, str]:
    # FireRed wake-gate backend literal via /debug/wake vad_telemetry
    # (same source the re-gate criterion reads: /stats vad_telemetry).
    tel = ((_url("/debug/wake", 8760) or {}).get("vad_telemetry") or {})
    be = str(tel.get("backend", "")) if isinstance(tel, dict) else ""
    if "omnivad" in be.lower() or "firered" in be.lower():
        return (OK, be)
    if be:
        return (WARN, f"{be} (fallback?)")
    return (WARN, "unknown — engine offline or telemetry missing")


CHECKS: list[tuple[str, object]] = [
    ("voice engine :8760", _c_engine),
    ("voice-loop service", _c_voice_loop),
    ("mic capture switch", _c_mic),
    ("vad gate (FireRed)", _c_vad_gate),
    ("parakeet ASR :8765", _c_parakeet),
    ("sovits TTS :9880", _c_sovits),
    ("pocket TTS :9890", _c_pocket),
    ("orchestrator :8771", _c_orchestrator),
    ("HF token", _c_hf_token),
    ("wake thresholds", _c_wake),
]


def telemetry() -> str:
    """B3: /stats ports + /sysmon alerts + /heartbeat — engine's own view.

    String, not widgets: joins the progressive Static render (fast, and
    the page never crashes if the engine is mid-restart).
    """
    from ..engine import ENGINE, safe
    lines: list[str] = []
    stats = safe(ENGINE.stats, None)
    if stats:
        ports = stats.get("ports") or {}
        if ports:
            cells = "  ".join(
                f"[{theme.HEALTHY}]{p}[/{theme.HEALTHY}]" if up
                else f"[{theme.FAILED}]{p}[/{theme.FAILED}]"
                for p, up in sorted(ports.items(), key=lambda kv: int(kv[0])))
            lines.append(f"  [b]ports[/b]  {cells}")
        gpu = stats.get("gpu") or {}
        if gpu.get("vram_total_gb"):
            lines.append(
                f"  [b]gpu[/b]    {gpu.get('util_pct', 0)}% util · "
                f"{gpu.get('vram_used_gb', 0):.1f}/"
                f"{gpu['vram_total_gb']:.0f}G VRAM")
        if stats.get("llm_mode"):
            lines.append(f"  [b]llm[/b]    {stats['llm_mode']}")
    mon = safe(ENGINE.sysmon, None)
    if mon and mon.get("alerts"):
        for a in mon["alerts"][-6:]:
            lvl = str(a.get("level", "?"))
            col = (theme.FAILED if lvl.lower() in ("crit", "error", "fail")
                   else theme.WAITING)
            lines.append(f"  [{col}]▲[/{col}] [{theme.DIM}]{lvl:<5}"
                         f"[/{theme.DIM}] {a.get('message', '')}")
    hb = safe(ENGINE.heartbeat, None)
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


def _summary(rows: list[tuple[str, str, str]]) -> str:
    """Banner computed from row states: 'X ok · Y warn · Z fail', tinted."""
    lv = [LEVEL.get(g, "warn") for g, _n, _d in rows]
    ok, warn, bad = (lv.count("ok"), lv.count("warn"), lv.count("fail"))
    parts = [f"[{theme.HEALTHY}]{ok} ok[/{theme.HEALTHY}]",
             f"[{theme.WAITING}]{warn} warn[/{theme.WAITING}]",
             f"[{theme.FAILED}]{bad} fail[/{theme.FAILED}]"]
    return " · ".join(parts)


class DoctorPage(Static):
    """F6 — r re-runs, esc back to dash."""

    can_focus = True

    def __init__(self, **kw) -> None:
        super().__init__(f"[b]DOCTOR[/b]\n\n  {STATUS_GLYPH['idle']} "
                         "Waiting to run diagnostics…", **kw)

    def on_show(self) -> None:
        # P15: TUI4_FROZEN=1 (snapshot gate) skips the live sweep — its
        # progressive "checking i/n" render is timing-dependent by design.
        if os.environ.get("TUI4_FROZEN") == "1":
            return
        # on_show can fire twice (push + screen-swap) — @work(exclusive)
        # then cancels the first sweep mid-flight and restarts it, which
        # doubles the sweep time and races the test's completion poll.
        # A sweep already in flight for this page is allowed to finish.
        if self._sweeping:
            return
        self.recheck()

    _sweeping = False

    @work(thread=True, exclusive=True)
    def recheck(self) -> None:
        self._sweeping = True
        try:
            self._sweep()
        finally:
            self._sweeping = False

    def _sweep(self) -> None:
        rows: list[tuple[str, str, str]] = []
        n = len(CHECKS)
        for i, (name, fn) in enumerate(CHECKS):
            self.app.call_from_thread(
                self.update, f"[b]DOCTOR[/b] — checking {i + 1}/{n} "
                             f"· {name} …\n\n"
                             + "\n".join(_row(g, nm, d)
                                         for g, nm, d in rows))
            try:
                glyph, detail = fn()  # type: ignore[operator]
            except Exception as e:  # a probe must never kill the sweep
                glyph, detail = WARN, f"probe error: {type(e).__name__}"
            rows.append((glyph, name, detail))
        head = (f"[b]DOCTOR[/b] — {_summary(rows)}\n\n")
        body = "\n".join(_row(g, nm, d) for g, nm, d in rows)
        stamp = time.strftime("%H:%M:%S")
        # B3: engine telemetry (ports/gpu/alerts/heartbeat) after sweep
        self.app.call_from_thread(
            self.update, f"{head}{body}\n\n"
            f"  [{theme.DIM}]checked at {stamp}[/{theme.DIM}]\n\n"
            + telemetry()
            + "\n\n  r re-run · esc back")

    def on_key(self, event) -> None:
        if event.key == "r":
            self.update(f"[b]DOCTOR[/b]\n\n  {STATUS_GLYPH['idle']} "
                        "Starting diagnostics…")
            self.recheck()
            event.prevent_default()
        elif event.key == "escape":
            self.app.action_page("dash")
            event.prevent_default()
