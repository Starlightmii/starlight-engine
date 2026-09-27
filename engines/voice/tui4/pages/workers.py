"""F3 Workers — grouped service registry with detail pane (rebuilt).

Layout: list 45% | detail 55%. Groups LOOP/ENGINE/TTS/ASR/LLM/ROUTER/
POCKET; CPU twins indent under their GPU primary, pocket adapter under
pocket TTS. Status semantics: ● running · ▲ activating/not-enabled ·
○ standby-idle · ✕ down/failed; dimmed "↳ blocked by <dep>" cascade when
a dependency is down. Enter on critical units (engine, voice loop)
pops a confirm modal; everything else toggles instantly. P swaps the
GPU↔CPU twin via Settings (asr_device/llm_device). "/" filters rows.

Data model: SERVICES = (group, name, unit, desc, role[, dep-unit])
  role: "primary" | "standby" (standby-idle renders ○, never ✕/down)
  dep:  unit this row depends on → blocked cascade when dep is down

One batched probe per refresh: `systemctl show -p ...` per unit
(state/PID/mem/restarts/exit/since), `is-enabled` for the
not-enabled-at-boot amber flag, one `journalctl -n 15` for the detail
tail, one `nvidia-smi` for VRAM. Counts only in the status line; key
hints live in the footer ContextBar (P5).
"""
from __future__ import annotations

import time
from collections import deque
from typing import TYPE_CHECKING, cast

from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Input, Sparkline, Static

from ..theme import STATUS_GLYPH

if TYPE_CHECKING:  # circular at runtime (app.py imports this page)
    from ..app import StarlightApp

# ── registry ────────────────────────────────────────────────────
# (group, name, unit, desc, role[, dep-unit])
SERVICES = [
    ("LOOP",   "voice loop",        "starlight-voice-loop.service",
     "pipeline wake→ASR→LLM→TTS :8760", "primary",
     "starlight-engine.service"),
    ("ENGINE", "engine core",       "starlight-engine.service",
     "orchestrator :8771 (status/events bus)", "primary"),
    ("TTS",    "moonlight TTS",     "moonlight-tts.service",
     "SoVITS qiqi+Mi :9880", "primary"),
    ("ASR",    "parakeet ASR (GPU)", "parakeet-asr.service",
     "Parakeet-Unified EN 0.6B fp16 WS :8765", "primary"),
    ("ASR",    "↳ parakeet ASR (CPU)", "parakeet-cpu.service",
     "sherpa-onnx int8 WS :8765 — 0 VRAM, slower", "standby"),
    ("LLM",    "local LLM (GPU)",   "starlight-llm.service",
     "MiniCPM5-2B llama.cpp :8081", "primary"),
    ("LLM",    "↳ local LLM (CPU)", "starlight-llm-cpu.service",
     "MiniCPM5-2B -ngl 0 :8081 — 0 VRAM, slower", "standby"),
    ("ROUTER", "omniroute",         "omniroute.service",
     "cloud LLM router :20128 (Fastest mode)", "primary"),
    ("POCKET", "pocket TTS",        "pocket-tts.service",
     "kyutai fallback :9890", "primary"),
    ("POCKET", "↳ pocket adapter",  "pocket-persona-adapter.service",
     "pocket→persona bridge :9881", "primary",
     "pocket-tts.service"),
]

CRITICAL = {"starlight-engine.service", "starlight-voice-loop.service"}
DEP_NAME = {"starlight-engine.service": "engine core",
            "pocket-tts.service": "pocket TTS"}
TWIN_KEY = {"ASR": "asr_device", "LLM": "llm_device"}

SHOW_PROPS = ("ActiveState,SubState,ExecMainPID,MemoryCurrent,NRestarts,"
              "ExecMainStatus,ActiveEnterTimestamp,ActiveEnterTimestampMonotonic")

# status word → STATUS_GLYPH key
_GLYPH = {"running": "ok", "failed": "err", "down": "err", "standby": "idle"}


def _parse_show(out: str) -> dict:
    """Parse `systemctl show -p a,b,c` output. Tolerates the snapshot
    freeze shim (plain "active\\n" → canned running dict)."""
    kv = {}
    for line in out.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            kv[k.strip()] = v.strip()
    if not kv and out.strip() == "active":
        kv = {"ActiveState": "active", "SubState": "running",
              "ExecMainPID": "0", "MemoryCurrent": "268435456",
              "NRestarts": "0", "ExecMainStatus": "0",
              "ActiveEnterTimestamp": "", "ActiveEnterTimestampMonotonic": "0"}
    return kv


class ConfirmScreen(ModalScreen[bool]):
    """Enter on a critical unit — y confirms, n/Esc aborts."""

    BINDINGS = [("y", "confirm", "yes"), ("n", "cancel", "no"),
                ("escape", "cancel", "no")]

    def __init__(self, unit: str, verb: str) -> None:
        super().__init__()
        self._unit, self._verb = unit, verb

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Static(f"[b]{self._verb}[/b] [cyan]{self._unit}[/cyan]?",
                         id="confirm-text")
            yield Static("[dim]critical unit — y confirm · n/Esc cancel[/dim]",
                         id="confirm-hint")

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class WorkersPage(Widget):
    can_focus = True

    BINDINGS = [
        ("r", "refresh", "refresh"),
        ("up", "move(-1)", "up"),
        ("down", "move(1)", "down"),
        ("enter", "toggle_selected", "start/stop"),
        ("p", "place", "GPU↔CPU"),
        ("slash", "filter", "filter"),
        ("escape", "clear", "clear"),
    ]

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._sel = 0
        self._states: list[str] = ["unknown"] * len(SERVICES)
        self._info: list[dict] = [{} for _ in SERVICES]
        self._enabled: list[str] = ["unknown"] * len(SERVICES)
        self._vram: dict[int, str] = {}          # pid → MiB string
        self._filter = ""
        self._hist: deque[int] = deque(maxlen=24)
        self._hist_unit: int | None = None

    # ── layout ──────────────────────────────────────────────────
    def compose(self) -> ComposeResult:
        with Horizontal(id="workers-body"):
            with Vertical(id="workers-left"):
                yield Input(placeholder="/ filter", id="w-filter")
                with VerticalScroll(id="workers-list"):
                    prev = None
                    for idx in range(len(SERVICES)):
                        grp = SERVICES[idx][0]
                        if grp != prev:  # group header (P1)
                            yield Static(f"▌{grp}", classes="wgroup",
                                         id=f"wg-{idx}")
                            prev = grp
                        yield Static("", classes="worker-row", id=f"w-{idx}")
                yield Static("", id="workers-hint")
            with VerticalScroll(id="worker-detail"):
                yield Static("select a row", id="wd-vitals")
                yield Sparkline([], id="wd-spark")
                yield Static("", id="wd-journal")

    def on_mount(self) -> None:
        self._render_all()
        self.action_refresh()
        self.set_interval(4, self._tick)

    def _tick(self) -> None:
        if self.display:
            self.action_refresh()

    # ── probing (one batched pass) ──────────────────────────────
    @work(thread=True, exclusive=True)
    def action_refresh(self) -> None:
        import subprocess
        for idx, row in enumerate(SERVICES):
            unit = row[2]
            try:
                out = subprocess.run(
                    ["systemctl", "--user", "show", unit,
                     f"-p{SHOW_PROPS}", "--no-pager"],
                    capture_output=True, text=True, timeout=5).stdout
                self._info[idx] = _parse_show(out)
                self._states[idx] = self._info[idx].get(
                    "ActiveState", "unknown")
                try:
                    self._enabled[idx] = subprocess.run(
                        ["systemctl", "--user", "is-enabled", unit],
                        capture_output=True, text=True, timeout=5
                    ).stdout.strip()
                except Exception:
                    self._enabled[idx] = "unknown"
            except Exception:
                self._states[idx] = "unknown"
                self._info[idx] = {}
        # nvidia-smi is optional (no GPU / shim): absent map is fine
        self._vram = {}
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-compute-apps=pid,used_memory",
                 "--format=csv,noheader"], capture_output=True, text=True,
                timeout=5).stdout
            for line in out.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) == 2 and parts[0].isdigit():
                    self._vram[int(parts[0])] = parts[1]
        except OSError:
            self._vram = {}
        self.app.call_from_thread(self._render_all)

    # ── status semantics (P2) ───────────────────────────────────
    def _status_of(self, idx: int) -> tuple[str, str]:
        """→ (word, glyph-key) for row idx."""
        st = self._states[idx]
        role = SERVICES[idx][4]
        enabled = self._enabled[idx]
        if st == "active":
            if enabled in ("disabled", "masked"):
                return "running · not-enabled-at-boot", "warn"
            return "running", "ok"
        if st in ("activating", "reloading"):
            return st, "warn"
        if st == "failed":
            return "failed", "err"
        if st == "inactive":
            if role == "standby":
                return "standby", "idle"
            return "down", "err"
        return st or "?", "idle"

    def _blocked_by(self, idx: int) -> str | None:
        """Dependency down → blocked hint text (P1 cascade)."""
        if len(SERVICES[idx]) <= 5:
            return None
        dep = SERVICES[idx][5]
        dep_idx = next((i for i, r in enumerate(SERVICES)
                        if r[2] == dep), None)
        if dep_idx is not None and self._states[dep_idx] not in (
                "active", "unknown"):  # unknown = still probing, no alarm
            return DEP_NAME.get(dep, dep)
        return None

    # ── metrics (P4) ────────────────────────────────────────────
    def _pid(self, idx: int) -> int:
        try:
            return int(self._info[idx].get("ExecMainPID", "0") or 0)
        except (TypeError, ValueError):
            return 0

    def _uptime(self, idx: int) -> str:
        info = self._info[idx]
        if not info.get("ActiveEnterTimestamp"):
            return ""  # no real timestamp (frozen shim) — never fake an uptime
        mono = info.get("ActiveEnterTimestampMonotonic", "")
        try:
            up = max(0, int(time.monotonic()) - int(mono) // 1_000_000)
        except (TypeError, ValueError):
            return ""
        h, rem = divmod(up, 3600)
        m, s = divmod(rem, 60)
        return f"{h}h{m:02d}m" if h else (f"{m}m{s:02d}s" if m else f"{s}s")

    def _mem_str(self, idx: int) -> str:
        try:
            mem = int(self._info[idx].get("MemoryCurrent", "") or 0)
        except (TypeError, ValueError):
            return ""
        if mem <= 0 or mem >= 2**63:
            return ""  # systemd sentinel for "no current memory" (inactive)
        s = f"{mem / (1024 * 1024):.0f}M"
        vr = self._vram.get(self._pid(idx))
        if vr:
            s += f"+{vr}"
        return s

    def _metrics(self, idx: int) -> str:
        """Inline mini-metrics: up · rst · mem (P4)."""
        info = self._info[idx]
        if not info:
            return ""
        parts = []
        if up := self._uptime(idx):
            parts.append(f"up {up}")
        rst = info.get("NRestarts", "")
        if rst and rst not in ("0", "?"):
            parts.append(f"{rst} rst")
        if mem := self._mem_str(idx):
            parts.append(mem)
        return " · ".join(parts)

    # ── rendering (cursor cache — no systemctl here) ────────────
    def _visible(self) -> list[int]:
        """Row indices passing the current filter."""
        f = self._filter.lower()
        if not f:
            return list(range(len(SERVICES)))
        return [i for i, r in enumerate(SERVICES)
                if f in r[1].lower() or f in r[2].lower()
                or f in r[3].lower()]

    def _render_all(self) -> None:
        self._render_rows()
        self._render_detail()
        self._render_counts()

    def _render_rows(self) -> None:
        vis = set(self._visible())
        heads = []  # (idx, group) — headers visible only when their group is
        prev = None
        for idx, row in enumerate(SERVICES):
            if row[0] != prev:
                heads.append((idx, row[0]))
                prev = row[0]
            w = self.query_one(f"#w-{idx}", Static)
            if idx not in vis:
                w.add_class("hidden")
                continue
            w.remove_class("hidden")
            name, unit, desc = row[1], row[2], row[3]
            word, gkey = self._status_of(idx)
            glyph = STATUS_GLYPH[_GLYPH.get(word, "idle")]
            sel = "▸" if idx == self._sel else " "
            indent = "  " if name.startswith("↳") else ""
            line = f"{sel} {glyph} {indent}{name}"
            if (m := self._metrics(idx)):
                line += f"  [dim]{m}[/dim]"
            line += f"  [dim]{unit} · {desc}[/dim]"
            if b := self._blocked_by(idx):
                line += f"  [dim]↳ blocked by {b}[/dim]"
            elif word not in ("running", "standby"):
                line += f"  [dim]{word}[/dim]"
            w.update(line)
        for hidx, grp in heads:
            shown = any(i in vis for i, r in enumerate(SERVICES)
                        if r[0] == grp)
            h = self.query_one(f"#wg-{hidx}", Static)
            if shown:
                h.remove_class("hidden")
            else:
                h.add_class("hidden")

    def _render_detail(self) -> None:
        idx = self._sel
        name, unit, desc = SERVICES[idx][1], SERVICES[idx][2], SERVICES[idx][3]
        info = self._info[idx]
        vitals = self.query_one("#wd-vitals", Static)
        if not info:
            vitals.update(f"[b]{name}[/b]\n[dim]probing…[/dim]")
            self.query_one("#wd-journal", Static).update("")
            return
        word, gkey = self._status_of(idx)
        glyph = STATUS_GLYPH[_GLYPH.get(word, "idle")]
        pid = self._pid(idx)
        vr = self._vram.get(pid)
        mem = self._mem_str(idx) or "—"
        since = info.get("ActiveEnterTimestamp", "") or "—"
        # placement tag (P8 affordance)
        place = ""
        if SERVICES[idx][0] in TWIN_KEY:
            other = "CPU" if "GPU" in name else "GPU"
            place = f"   [dim]P → {other}[/dim]"
        line = (f"[b]{name}[/b]  {glyph} [b]{word}[/b]{place}\n"
                f"[dim]unit[/dim] {unit}\n"
                f"[dim]{desc}[/dim]\n"
                f"[dim]since[/dim] {since}   [dim]up[/dim] "
                f"{self._uptime(idx) or '—'}\n"
                f"[dim]pid[/dim] {pid or '—'}   [dim]restarts[/dim] "
                f"{info.get('NRestarts', '?')}   [dim]last exit[/dim] "
                f"{info.get('ExecMainStatus', '?')}\n"
                f"[dim]mem[/dim] {mem}"
                + (f"   [dim]vram[/dim] {vr} MiB" if vr else ""))
        vitals.update(line)
        # memory sparkline — per-unit history, reset on switch
        if self._hist_unit != idx:
            self._hist.clear()
            self._hist_unit = idx
        try:
            self._hist.append(int(info.get("MemoryCurrent", "0") or 0))
        except (TypeError, ValueError):
            self._hist.append(0)
        self.query_one("#wd-spark", Sparkline).data = list(self._hist)
        self._journal(idx)

    @work(thread=True, exclusive=True, group="journal")
    def _journal(self, idx: int) -> None:
        import subprocess
        unit = SERVICES[idx][2]
        try:
            out = subprocess.run(
                ["journalctl", "--user", "-u", unit, "-n", "15",
                 "--no-pager", "-q", "-o", "cat"],
                capture_output=True, text=True, timeout=5).stdout
        except Exception:
            out = ""
        if out.strip() == "active":
            out = ""  # snapshot freeze shim — not a real journal line
        lines = [ln[:100] for ln in out.splitlines()][-15:]
        text = "\n".join(f"[dim]{ln}[/dim]" for ln in lines) or \
            "[dim](no journal)[/dim]"
        self.app.call_from_thread(
            self.query_one("#wd-journal", Static).update, text)

    def _render_counts(self) -> None:
        run = standby = down = 0
        for idx in self._visible():
            word = self._status_of(idx)[0]
            if word == "running":
                run += 1
            elif word == "standby":
                standby += 1
            else:
                # down/failed/unknown/unprobed — anything not up is counted
                # (F3: unknown silently vanished, rows > total)
                down += 1
        self.query_one("#workers-hint", Static).update(
            f"{run} running · {standby} standby · {down} down")

    # ── actions ─────────────────────────────────────────────────
    def _flash(self, msg: str) -> None:
        """flash() lives on StarlightApp; base App type hides it."""
        cast("StarlightApp", self.app).flash(msg)

    def action_move(self, step: int) -> None:
        vis = self._visible()
        if not vis:
            return
        if self._sel not in vis:
            self._sel = vis[0] if step < 0 else vis[-1]
            self._render_all()
            return
        nxt = vis.index(self._sel) + step
        self._sel = vis[max(0, min(nxt, len(vis) - 1))]
        self._render_all()

    def action_filter(self) -> None:
        inp = self.query_one("#w-filter", Input)
        inp.display = True
        inp.focus()

    def on_input_changed(self, ev: Input.Changed) -> None:
        if ev.input.id != "w-filter":
            return
        self._filter = ev.value
        vis = self._visible()
        if self._sel not in vis and vis:
            self._sel = vis[0]
        self._render_all()

    def action_clear(self) -> None:
        inp = self.query_one("#w-filter", Input)
        if self._filter or inp.display:
            inp.value = ""
            inp.display = False
            self._filter = ""
            self._render_all()

    def action_toggle_selected(self) -> None:
        """Sync guard: critical units confirm first (P3)."""
        unit = SERVICES[self._sel][2]
        verb = "start" if self._states[self._sel] != "active" else "stop"

        def cb(result: bool | None) -> None:
            if result:
                self._toggle_worker()

        if unit in CRITICAL and not isinstance(self.app.screen, ConfirmScreen):
            self.app.push_screen(ConfirmScreen(unit, verb), cb)
        else:
            self._toggle_worker()

    @work(thread=True, exclusive=True)
    def _toggle_worker(self) -> None:
        import subprocess
        idx = self._sel
        unit = SERVICES[idx][2]
        verb = "start" if self._states[idx] != "active" else "stop"
        try:
            subprocess.run(["systemctl", "--user", verb, unit],
                           capture_output=True, text=True, timeout=15)
        except Exception as e:
            self._flash(f"{unit}: {e}")
            return
        time.sleep(1.5)  # settle
        self.action_refresh()
        self._flash(f"{unit} {verb} ✓")

    def action_place(self) -> None:
        """GPU↔CPU twin swap via the Settings registry (P8)."""
        grp = SERVICES[self._sel][0]
        key = TWIN_KEY.get(grp)
        if not key:
            self._flash("no placement twin")
            return
        from . import settings  # local: settings.py is huge, avoid upfront cost
        ack = settings.run(key, app=self.app)
        self.action_refresh()
        self._flash(ack or f"{grp} placement → {key}")
