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
  w = watch (re-sweep while shown) → per-row verdict history + flap count.
  d = detail (what the check means, its sparkline, its restart target).
  x = save report. Rows are severity-ordered; root-cause notes verified
  against actual unit deps. Header-triad agreement asserted in-render.
  Raw telemetry stays under LOG; 'r' re-runs.

Probes (each → verdict + source + detail + restart unit per §R3.4):
  engine :8760 /health       voice loop service        capture device switch
  vad gate (FireRed)         parakeet ASR :8765        sovits TTS :9880
  pocket TTS :9890           orchestrator :8771        HF token / wake thr
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import time
import urllib.request
from collections.abc import Callable
from typing import TYPE_CHECKING, cast

from textual import work
from textual.widgets import Static

from .. import theme
from ..theme import STATUS_GLYPH

if TYPE_CHECKING:  # circular at runtime (app.py imports this page)
    from ..app import StarlightApp

OK, WARN, FAIL = (STATUS_GLYPH["ok"], STATUS_GLYPH["warn"],
                  STATUS_GLYPH["err"])   # memory.py imports these glyph pairs
COLOR = {"ok": theme.HEALTHY, "warn": theme.WAITING, "fail": theme.FAILED}
# severity order: what's broken reads first, not what's comfortable
SEV = {"fail": 0, "warn": 1, "ok": 2}
GLYPH = {"ok": OK, "warn": WARN, "fail": FAIL, "flap": WARN}

# system_monitor re-alerts the same key every 300s while a fault lives;
# an older event is history. ONE constant, used by both the log filter
# and the flap verdict — so the log can never disagree with a row by drift.
ALERT_COOLDOWN_S = 300.0
WATCH_S = 20.0

# (level, message, source label, what-it-means, restart unit or "")
Probe = tuple[str, str, str, str, str]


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

def _c_parakeet() -> Probe:
    # health via the HTTP admin port :8766 — raw-probing the WS port :8765
    # makes the ASR server log "opening handshake failed" on every poll
    ok = _url("/health", 8766) is not None
    return ("ok" if ok else "fail",
            "up" if ok else "down — voice loop degraded",
            "GET :8766/health",
            "Parakeet ASR serves audio on WS :8765; its admin HTTP :8766 "
            "carries /health. Up here + crit in the log = it flapped.",
            "parakeet-asr")

def _c_sovits() -> Probe:
    up = _port_open(9880)
    return ("ok" if up else "fail", "up" if up else "down", "tcp :9880",
            "SoVITS TTS — the moonlight engine, qiqi + Mi voices.",
            "moonlight-tts")

def _c_pocket() -> Probe:
    up = _port_open(9890)
    return ("ok" if up else "warn", "up" if up else "down", "tcp :9890",
            "Pocket TTS (kyutai) — the CPU fallback that answers when "
            "SoVITS is off or fails.", "pocket-tts")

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

def _c_wake() -> Probe:
    wake = ((_url("/stats", 8760) or {}).get("wake") or {})
    thr = (wake.get("threshold") or {})
    detail = ("what the wake scorer must beat, per persona, from /stats. "
              "Raise it to ignore more, lower it to wake easier.")
    if thr:
        return ("ok", f"moon {_num(thr.get('moonlight')):.2f} / "
                f"zt {_num(thr.get('zero_two')):.2f}",
                "GET :8760/stats", detail, "")
    return ("warn", "engine offline — unknown", "GET :8760/stats",
            detail, "")

CHECKS: list[tuple[str, Callable[[], Probe]]] = [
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

def _pnum(k: str) -> int:
    try:
        return int(k)
    except ValueError:
        return 0

def _spark(versions: list[str]) -> str:
    """Per-check verdict history, oldest→newest: · ok  ▲ warn  ✗ fail."""
    ch = {"ok": "·", "warn": "▲", "fail": "✗"}
    return "".join(ch.get(v, "?") for v in versions[-22:]) or "—"

def alert_age(alerts: list[dict], unit: str, now: float) -> float:
    """Age of the NEWEST engine event naming this unit (0.0 = never).

    system_monitor keys service faults `svc:<unit>`, so the row that owns
    the unit and the event that names it meet on one string — no fuzzy
    name matching to drift.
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
        ts = alert_age(alerts, r["unit"], now)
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

def _fmt_row(r: dict, now: float) -> str:
    """One check row: glyph + name + verdict, tinted by level."""
    flap = "flap" in r["flags"]
    lvl = "flap" if flap else r["level"]
    c = COLOR[lvl if lvl in COLOR else "warn"]
    tag = (f" {WARN} flap" if flap
           else f" {STATUS_GLYPH['idle']} recovered" if "recovered" in r["flags"]
           else "")
    return (f"  {GLYPH[lvl]}  [{c}]{r['name']:<23} {r['msg']}{tag}[/{c}]"
            f"  [{theme.DIM}]{r['src']} · {_ago(now - r['t'])}[/]")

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
    from ..engine import ENGINE, safe
    now = time.time()
    lines: list[str] = []
    stats = safe(ENGINE.stats, None)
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
                f"  [b]gpu[/b]    {gpu.get('util_pct', 0)}% util · "
                f"{gpu.get('vram_used_gb', 0):.1f}/"
                f"{gpu['vram_total_gb']:.0f}G VRAM")
        if stats.get("llm_mode"):
            lines.append(f"  [b]llm[/b]    {stats['llm_mode']}")
    mon = safe(ENGINE.sysmon, None)
    if mon and mon.get("alerts"):
        for age, a in live_alerts(mon["alerts"], now)[-6:]:
            lvl = str(a.get("level", "?"))
            col = (theme.FAILED if lvl.lower() in ("crit", "error", "fail")
                   else theme.WAITING)
            lines.append(f"  [{col}]▲[/{col}] [{theme.DIM}]{lvl:<5}"
                         f"[/{theme.DIM}] [{theme.DIM}]{_age(age)} ago[/]  "
                         f"{a.get('message', '')}")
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

class DoctorPage(Static):
    """F6 — r re-run · enter restart · w watch · d detail · x report."""
    can_focus = True

    BINDINGS = [
        ("r", "recheck", "re-run"),
        ("up", "move(-1)", "up"),
        ("down", "move(1)", "down"),
        ("enter", "fix", "restart"),
        ("w", "watch", "watch"),
        ("d", "detail", "detail"),
        ("x", "report", "report"),
        ("escape", "back", "back"),
    ]

    def __init__(self, **kw) -> None:
        super().__init__(f"[b]DOCTOR[/b]\n\n  {STATUS_GLYPH['idle']} "
                         "Waiting to run diagnostics...", **kw)
        self._rows: list[dict] = []        # severity-ordered painted view
        self._cursor = 0                   # selection into _rows
        self._detail = False
        self._watch = False
        self._hist: dict[str, list[tuple[float, str]]] = {}  # verdict history
        self._alerts: list[dict] = []
        self._units: dict[str, bool] = {}  # unit → installed on this box
        self._flash = ""
        self._text = ""
        self._watch_timer = None

    # ── lifecycle ─────────────────────────────────────────────────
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

    def on_hide(self) -> None:
        self._watch_off()  # never poll for a page nobody is looking at

    _sweeping = False

    @work(thread=True, exclusive=True)
    def recheck(self) -> None:
        self._sweeping = True
        try:
            self._sweep()
        finally:
            self._sweeping = False

    def _sweep(self) -> None:
        n = len(CHECKS)
        rows: list[dict] = []
        for i, (name, fn) in enumerate(CHECKS):
            try:
                level, msg, src, detail, unit = fn()
            except Exception as e:   # one crashing probe must not kill the sweep
                level, msg, src = "warn", f"probe failed: {type(e).__name__}", name
                detail, unit = "", ""
            rows.append({"name": name,
                         "level": level if level in SEV else "warn",
                         "msg": msg, "src": src, "detail": detail,
                         "unit": unit, "flags": set(), "t": time.time()})
            self.app.call_from_thread(
                self.update, f"[b]DOCTOR[/b]  checking {i + 1}/{n} — {name}...")
        self._alerts = self._sysmon_alerts()
        self._reconcile(rows)
        now = time.time()
        for r in rows:
            h = self._hist.setdefault(r["name"], [])
            h.append((now, r["level"]))
            del h[:-40]
        for u in sorted({r["unit"] for r in rows if r["unit"]} - set(self._units)):
            self._units[u] = self._unit_exists(u)
        self.app.call_from_thread(self._commit, rows)

    def _commit(self, rows: list[dict]) -> None:
        # severity order (P5); the selected row keeps its name across re-runs
        sel = self._rows[self._cursor]["name"] if self._rows else ""
        rows.sort(key=lambda r: (SEV[r["level"]], r["name"]))
        self._rows = rows
        self._cursor = next((i for i, r in enumerate(rows)
                             if r["name"] == sel), 0)
        self._paint()

    # ── single source of truth ────────────────────────────────────
    def _sysmon_alerts(self) -> list[dict]:
        from ..engine import ENGINE, safe
        out: list[dict] = []
        for a in (safe(ENGINE.sysmon, None) or {}).get("alerts") or []:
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
    def _paint(self) -> None:
        if not self._rows:
            return
        self._reconcile(self._rows)   # ages grow between sweeps too
        now = time.time()
        last = max((r["t"] for r in self._rows), default=now)
        head = (f"[b]DOCTOR[/b]  —  {_summary(self._rows)}   "
                f"[{theme.DIM}]sweep {_ago(now - last)} · "
                f"fresh probe beats event · events ≤{_age(ALERT_COOLDOWN_S)}[/]")
        lines = [head, ""]
        for i, r in enumerate(self._rows):
            lines.append((f"[{theme.SOLAR}]›[/] " if i == self._cursor else "  ")
                         + _fmt_row(r, now))
            if self._detail and i == self._cursor:
                lines.append(f"      [{theme.DIM}]{r['detail']}[/]")
                hist = [v for _t, v in self._hist.get(r["name"], [])]
                lines.append(f"      [{theme.DIM}]history  {_spark(hist)}"
                             f" · flips {self._flips(r['name'])} ≤5m[/]")
                if r["unit"]:
                    installed = self._units.get(r["unit"], True)
                    lines.append(
                        f"      [{theme.DIM}]fix  [/]"
                        + (f"[{theme.SOLAR}]enter[/] = systemctl --user "
                           f"restart {r['unit']}.service" if installed else
                           f"[{theme.DIM}]{r['unit']}.service not "
                           f"installed here[/]"))
        lines += ["", f"[b]LOG[/b]  [{theme.DIM}]engine's own view · live "
                      f"faults only, age-stamped[/]", telemetry()]
        note = self._cascade_note()
        if note:
            lines += ["", note]
        triad = self._triad_note()
        if triad:
            lines += ["", triad]
        if self._watch:
            lines.append(f"[{theme.MOONLIGHT}]♡ watch ON[/]  [{theme.DIM}]"
                         f"re-sweep every {WATCH_S:.0f}s · w stops[/]")
        if self._flash:
            lines.append(f"[{theme.QUANTA}]{self._flash}[/]")
        lines.append(f"  [{theme.DIM}]r re-run · enter restart · w watch · "
                     f"d detail · x report · esc back[/]")
        self._text = "\n".join(lines)
        self.update(self._text)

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
                "asr": by.get("parakeet ASR :8765") == "ok",
                "tts": (by.get("sovits TTS :9880") == "ok"
                        or by.get("pocket TTS :9890") == "ok")}
        bad = sorted(k for k in st if k in mine and st[k] != mine[k])
        if not bad:
            return ""
        return (f"[{theme.WAITING}]⚠ header triad disagrees on "
                f"{' '.join(bad)} — header = 5s cache, rows = fresh "
                f"probes[/]")

    # ── actions ───────────────────────────────────────────────────
    def action_recheck(self) -> None:
        self.recheck()

    def action_move(self, step: int) -> None:
        if self._rows:
            self._cursor = max(0, min(len(self._rows) - 1,
                                      self._cursor + step))
            self._paint()

    def action_detail(self) -> None:
        self._detail = not self._detail
        self._paint()

    def action_back(self) -> None:
        # esc SWITCHES pages (the old on_key contract), it doesn't focus a
        # widget — focusing would leave the doctor on screen.
        cast("StarlightApp", self.app).action_page("dash")

    def action_watch(self) -> None:
        if self._watch:
            self._watch_off()
            self._flash = "watch off"
        else:
            self._watch = True
            self._watch_timer = self.set_interval(WATCH_S, self.recheck)
            self._flash = f"watch on · re-sweep every {WATCH_S:.0f}s"
        self._paint()

    def _watch_off(self) -> None:
        self._watch = False
        if self._watch_timer:
            self._watch_timer.stop()
            self._watch_timer = None

    def action_report(self) -> None:
        path = os.path.expanduser("~/.local/state/starlight/tui/doctor-report.md")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            plain = re.sub(r"\[/?[a-z#0-9 ._\-]*\]", "", self._text)
            with open(path, "w") as f:
                f.write(f"# doctor report — {time.strftime('%F %T')}\n\n"
                        f"```\n{plain}\n```\n")
            self._flash = f"report → {path}"
        except OSError as e:
            self._flash = f"report failed: {e}"
        self._paint()

    def action_fix(self) -> None:
        if not self._rows:
            return
        r = self._rows[self._cursor]
        unit = r["unit"]
        if not unit or not self._units.get(unit, True):
            self._flash = f"{r['name']} — nothing to restart here"
            self._paint()
            return
        from .workers import ConfirmScreen  # the proven critical-confirm modal

        def cb(result: bool | None) -> None:
            if result:
                self._restart(unit)

        self.app.push_screen(ConfirmScreen(unit, "restart"), cb)

    @work(thread=True, exclusive=True)
    def _restart(self, unit: str) -> None:
        try:
            p = subprocess.run(["systemctl", "--user", "restart",
                                unit + ".service"],
                               capture_output=True, text=True, timeout=20)
            ok, out = p.returncode == 0, (p.stdout + p.stderr).strip()[:90]
        except Exception as e:
            ok, out = False, str(e)[:90]
        time.sleep(1.5)  # settle, same as the F3 toggle path

        def done() -> None:
            self._flash = f"restart {unit} " + ("✓" if ok else f"✗ {out}")
            self._paint()

        self.app.call_from_thread(done)
        self._sweep()
