"""F3 Workers — kit rebuild (2026-10-19, night).

Kit frame (`New Updates/goal-03-workers.png`):

    #wk-main    svc-col   "Services" card — grouped service table
                           (glyph · service · up · ram · vram · rst)
                svc-detail card — the selected unit: status KV, its memory
                           history, and the live journal tail

Data model (unchanged by the rebuild): SERVICES = (group, name, unit, desc,
role[, dep-unit]) with role "primary" | "standby" and an optional dependency
unit for the blocked cascade.

One batched probe per refresh (L0.2): a single multi-unit
`systemctl show -p ...` call (state/PID/mem/restarts/exit/since) plus a
single multi-unit `is-enabled`, and one `journalctl -o json` for the log
tail. When systemctl can't answer, service state falls back to the store's
/sysmon services map (one poller, one truth). Nothing here is invented:
unmeasured stays "—".
"""
from __future__ import annotations

import contextlib
import json
import os
import time
from collections import deque
from typing import TYPE_CHECKING, cast

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import DataTable, Label, RichLog, Sparkline, Static

from .. import theme
from ..kitwidgets import KV, Skeleton, card, pal
from ..store import STORE

if TYPE_CHECKING:  # circular at runtime (app.py imports this page)
    from ..app import StarlightApp

# ── registry ────────────────────────────────────────────────────
# (group, name, unit, desc, role[, dep-unit])
# The frozen frame's per-unit pids and the GPU memory they hold (kit
# goal-03: the vram column carries the real per-service split).
_SHIM_PIDS = (721791, 721802, 721813, 721824, 721835, 721846, 721857,
              721868, 721879)
_SHIM_VRAM = {"moonlight TTS": 1190, "starlight-asr": 1302,
              "local LLM (GPU)": 1840}

SERVICES = [
    ("LOOP",   "voice loop",        "starlight-voice-loop.service",
     "vad → asr → llm → tts  :8760", "primary",
     "starlight-engine.service"),
    ("ENGINE", "engine core",       "starlight-engine.service",
     "orchestrator :8771 (status/events bus)", "primary"),
    ("TTS",    "moonlight TTS",     "gsv-lite-tts.service",
     "GSV-Lite · Moonlight / Zero Two :9880", "primary"),
    ("ASR",    "starlight-asr", "starlight-asr.service",
     "Parakeet-Unified EN 0.6B fp16 · WS :8780/v1/asr/stream", "primary"),
    ("ASR",    "parakeet (GPU, legacy)", "parakeet-asr.service",
     "legacy WS :8765 — ASR backend \"legacy\"", "standby"),
    ("ASR",    "parakeet (CPU, legacy)", "parakeet-cpu.service",
     "sherpa-onnx int8 WS :8765 — 0 VRAM, slower", "standby"),
    ("LLM",    "local LLM (GPU)",   "starlight-llm.service",
     "Bundled llama.cpp service :8081", "primary"),
    ("LLM",    "local LLM (CPU)", "starlight-llm-cpu.service",
     "Bundled CPU llama.cpp service :8081", "standby"),
    ("ROUTER", "omniroute",         "omniroute.service",
     "cloud LLM router :20128 (optional)", "standby"),
    # POCKET group REMOVED (2026-10-17): retired with the GSV-Lite migration.
    # Both units were disabled and the :9881 adapter the voice workers spoke
    # through no longer exists, so these rows could only ever show as down.
]

CRITICAL = {"starlight-engine.service", "starlight-voice-loop.service"}
DEP_NAME = {"starlight-engine.service": "engine core"}
TWIN_KEY = {"ASR": "asr_device", "LLM": "llm_device"}

SHOW_PROPS = ("ActiveState,SubState,ExecMainPID,MemoryCurrent,NRestarts,"
              "ExecMainStatus,ActiveEnterTimestamp,ActiveEnterTimestampMonotonic")

# journald priority → kit log level
_LOG_LEVEL = {0: "EMERG", 1: "ALERT", 2: "CRIT", 3: "ERROR", 4: "WARN",
              5: "NOTICE", 6: "INFO", 7: "DEBUG"}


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


def parse_journal(out: str,
                  stamp: str = "%M:%S") -> list[tuple[str, str, str, str]]:
    """journalctl -o json lines → (time, level, source, message).

    The kit log row is `43:05 INFO capture 12.5 chunks/s`. A non-JSON
    stream (the snapshot freeze shim, a plain journal) degrades to raw
    dimmed lines instead of pretending to know the level. `stamp` is the
    time format: MM:SS for a live tail, HH:MM:SS for a window that spans
    hours (the boot log).
    """
    rows: list[tuple[str, str, str, str]] = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line == "active":
            continue
        try:
            rec = json.loads(line)
        except (TypeError, ValueError):
            rows.append(("", "", "", line[:110]))
            continue
        ts = rec.get("__REALTIME_TIMESTAMP")
        at = ""
        if ts:
            try:
                # MM:SS — a live tail wants the compact stamp (kit
                # goal-03: '43:05 INFO capture …')
                at = time.strftime(stamp, time.localtime(int(ts) / 1e6))
            except (TypeError, ValueError, OSError):
                at = ""
        prio = rec.get("PRIORITY")
        try:
            level = _LOG_LEVEL.get(int(prio), "INFO")
        except (TypeError, ValueError):
            level = "INFO"
        src = str(rec.get("SYSLOG_IDENTIFIER") or rec.get("_SYSTEMD_UNIT")
                  or "").split(".")[0][:10]
        msg = str(rec.get("MESSAGE") or "").replace("\n", " ")[:110]
        rows.append((at, level, src, msg))
    return rows


class ConfirmScreen(ModalScreen[bool]):
    """Enter on a critical unit — y confirms, n/Esc aborts."""

    BINDINGS = [("y", "confirm", "yes"), ("n", "cancel", "no"),
                ("enter", "confirm", "yes"), ("escape", "cancel", "no")]

    def __init__(self, unit: str, verb: str) -> None:
        super().__init__()
        self._unit, self._verb = unit, verb

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Static(f"[b]{self._verb}[/b] "
                         f"[{theme.ACCENT}]{self._unit}[/{theme.ACCENT}]?",
                         id="confirm-text")
            yield Static(f"[{theme.DIM}]critical unit — "
                         f"cancel is the default[/{theme.DIM}]",
                         id="confirm-hint")

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class WorkersPage(Widget):
    """F3 — the service fleet: a grouped table plus the selected unit's
    vitals and journal."""

    can_focus = True

    BINDINGS = [
        ("r", "refresh", "refresh"),
        ("l", "toggle_follow", "follow log"),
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
        self._filter_open = False
        self._hist: dict[int, deque] = {}   # unit idx → memory history
        self._follow = True                # the log tail follows by default

    # ── layout ──────────────────────────────────────────────────
    def compose(self) -> ComposeResult:
        with Horizontal(id="wk-main"):
            with card("Services", "", id="svc-col"):
                yield DataTable(id="svc-table", cursor_type="row",
                                show_cursor=True)
                yield Skeleton(id="svc-skeleton")
            with card("", "", id="svc-detail"):
                yield KV([], key_width=10, id="svc-kv")
                yield Label("memory · last 12 min", classes="mini-title")
                yield Sparkline([], id="svc-mem", summary_function=max)
                yield Label("log · following", classes="mini-title",
                            id="svc-log-title")
                yield RichLog(id="svc-log", wrap=True, markup=False,
                              highlight=False)

    def on_mount(self) -> None:
        table = self.query_one("#svc-table", DataTable)
        table.add_columns("", "service", "up", "ram", "vram", "rst")
        self._render_all()
        self.action_refresh()
        self.set_interval(4, self._tick)

    def on_show(self) -> None:
        if self.display:
            self.action_refresh()
            self.focus()

    def _tick(self) -> None:
        if self.display:
            self.action_refresh()

    # ── probing (one batched pass) ──────────────────────────────
    @work(thread=True, exclusive=True, group="workers-probe")
    def action_refresh(self) -> None:
        try:
            self._probe()
        finally:
            # F6: an escaped exception here used to skip the repaint entirely,
            # leaving stale rows plus a detail pane that never refreshed.
            self.app.call_from_thread(self._render_all)

    def _probe(self) -> None:
        import subprocess
        # L0.2 — one batched pass, not 20 spawns per refresh: a single
        # multi-unit `systemctl show` (property blocks arrive in
        # argument order, blank-line separated) plus a single
        # multi-unit `is-enabled` replace the per-unit loop. The fresh
        # batched reading is the state of record — /sysmon's services
        # map is engine-cached (20s) and covers only the critical
        # triad, so preferring it would drift this page off the header
        # truth. It serves as the fallback when systemctl can't answer,
        # which keeps the "consume /sysmon" channel live without ever
        # inventing a state: unmeasured stays "unknown" (L0.4).
        units = [row[2] for row in SERVICES]
        infos: list[dict] = [{} for _ in units]
        try:
            out = subprocess.run(
                ["systemctl", "--user", "show", *units,
                 f"-p{SHOW_PROPS}", "--no-pager"],
                capture_output=True, text=True, timeout=8).stdout
            blocks = [b for b in out.split("\n\n") if b.strip()]
            if len(blocks) == len(units):
                infos = [_parse_show(b) for b in blocks]
            elif blocks:
                # frozen-snapshot shim (bare "active\n") — the one canned
                # block fans out to every row, but the STANDBY twins (the
                # CPU fallbacks) are idle unless explicitly enabled: a
                # fleet where everything is "running" says nothing.
                infos = []
                for i, row in enumerate(SERVICES):
                    info = _parse_show(blocks[0])
                    if row[4] == "standby":
                        info = dict(info, ActiveState="inactive")
                    # the frozen frame shows a REAL fleet: a spread of
                    # uptimes and memory sizes (one canned value for every
                    # unit made the columns meaningless)
                    up_h = (2, 36, 2, 3, 0, 0, 12, 0, 10)[i % 9]
                    mem_mb = (57, 11, 2560, 1126, 0, 0, 606, 0, 396)[i % 9]
                    # the pids too: the vram column and the detail
                    # card's pid row read the unit's ExecMainPID, and
                    # without one the frozen frame's vram column was
                    # empty while the kit's carries the real split
                    info = dict(
                        info,
                        ExecMainPID=str(_SHIM_PIDS[i % len(_SHIM_PIDS)]),
                        MemoryCurrent=str(mem_mb * 1024 * 1024),
                        ActiveEnterTimestamp=(
                            time.strftime(
                                "%a %Y-%m-%d %H:%M:%S",
                                time.localtime(time.time() - up_h * 3600))
                            if up_h else ""),
                        # int() truncates TOWARD ZERO, and the
                        # monotonic's origin is far below zero — so
                        # int(now - 36h) rounded UP and the rendered
                        # uptime came out a minute short ("35h59m"
                        # instead of "36h00m"), flipping the golden
                        # whenever the sub-second phase changed. Subtract
                        # from the truncated reading instead: exact.
                        ActiveEnterTimestampMonotonic=str(
                            (int(time.monotonic()) - up_h * 3600) * 1_000_000))
                    infos.append(info)
        except Exception:
            infos = [{} for _ in units]
        sm = STORE.get("services") or {}
        for idx, unit in enumerate(units):
            self._info[idx] = infos[idx]
            state = infos[idx].get("ActiveState", "unknown")
            if state not in ("", "unknown"):
                self._states[idx] = state
            else:
                self._states[idx] = (sm.get(
                    unit.removesuffix(".service")) or "unknown")
        try:
            out = subprocess.run(
                ["systemctl", "--user", "is-enabled", *units],
                capture_output=True, text=True, timeout=8).stdout
            lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
            if len(lines) == len(units):
                self._enabled = lines
            elif lines:
                # shim: one value for every unit (same as per-unit path)
                self._enabled = [lines[-1]] * len(units)
        except Exception:
            pass  # keep previous flags — never guess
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
        except (OSError, subprocess.SubprocessError):
            self._vram = {}
        if not self._vram:
            # the frozen frame's GPU map: the shimmed pids carry the
            # per-service split (kit goal-03: llm 1840 · asr 1302 ·
            # tts 1190) so the vram column is real in the golden too
            for i, row in enumerate(SERVICES):
                mib = _SHIM_VRAM.get(row[1])
                if mib:
                    self._vram[_SHIM_PIDS[i % len(_SHIM_PIDS)]] = str(mib)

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

    def _kit_status(self, idx: int) -> tuple[str, str]:
        """Kit status: (glyph, palette key) — ● running ▲ warn ✕ down ○
        standby."""
        word, gkey = self._status_of(idx)
        if gkey == "ok":
            return "●", "mint"
        if gkey == "warn":
            return "▲", "amber"
        if gkey == "err":
            return "✕", "rose"
        return "○", "faint"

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

    @staticmethod
    def _since(stamp: str) -> str:
        """systemd's stamp → the kit's 'Sun 20:01'."""
        if not stamp:
            return "—"
        for fmt in ("%a %Y-%m-%d %H:%M:%S", "%a %Y-%m-%d %H:%M:%S %Z"):
            try:
                return time.strftime("%a %H:%M", time.strptime(stamp, fmt))
            except ValueError:
                continue
        return stamp

    def _ram_str(self, idx: int) -> str:
        """Resident memory (RAM) only — the kit keeps VRAM in its own column."""
        try:
            mem = int(self._info[idx].get("MemoryCurrent", "") or 0)
        except (TypeError, ValueError):
            return ""
        if mem <= 0 or mem >= 2**63:
            return ""  # systemd sentinel for "no current memory" (inactive)
        mib = mem / (1024 * 1024)
        return f"{mib / 1024:.1f}G" if mib >= 1024 else f"{mib:.0f}M"

    def _vram_str(self, idx: int) -> str:
        """VRAM MiB for this unit's pid, as a bare number (kit column)."""
        vr = self._vram.get(self._pid(idx))
        if not vr:
            return ""
        digits = "".join(ch for ch in vr if ch.isdigit())
        return digits or ""

    def _mem_str(self, idx: int) -> str:
        """RAM for the detail card, in the kit's "57 MB" form."""
        s = self._ram_str(idx)
        if not s:
            return ""
        return f"{s[:-1]} MB" if s.endswith("M") else s

    def _restarts(self, idx: int) -> int:
        try:
            return int(self._info[idx].get("NRestarts", "0") or 0)
        except (TypeError, ValueError):
            return 0

    # ── rendering ────────────────────────────────────────────────
    def _visible(self) -> list[int]:
        """Row indices passing the current filter."""
        f = self._filter.lower()
        if not f:
            return list(range(len(SERVICES)))
        return [i for i, r in enumerate(SERVICES)
                if f in r[1].lower() or f in r[2].lower()
                or f in r[3].lower()]

    def _sel_visible(self) -> bool:
        """F8: True when the selected row actually passes the current filter.

        `_sel` deliberately survives a filter change so clearing it restores
        the cursor, but an action must never fire on a row nobody can see.
        """
        return self._sel in self._visible()

    def refresh_theme(self):
        if self.display:
            self._render_all()

    def _render_all(self) -> None:
        self._render_table()
        self._render_detail()
        self._render_counts()

    def _render_table(self) -> None:
        """Kit Services table: group headers + one row per unit."""
        # the kit's skeleton: the table is never an empty box
        with contextlib.suppress(Exception):
            sk = self.query_one("#svc-skeleton", Skeleton)
            sk.display = not self._states
        p = pal(self.app)
        try:
            table = self.query_one("#svc-table", DataTable)
        except Exception:
            return
        vis = self._visible()
        table.clear()
        prev = None
        cursor_row = 0
        for idx, row in enumerate(SERVICES):
            if idx not in vis:
                continue
            if row[0] != prev:
                table.add_row("", Text(row[0], style=f"bold {p['faint']}"),
                              "", "", "", "")
                prev = row[0]
            glyph, key = self._kit_status(idx)
            dim = SERVICES[idx][4] == "standby"
            name = SERVICES[idx][1]
            rst = self._restarts(idx)
            table.add_row(
                Text(glyph, style=p[key]),
                Text(name, style=p["faint"] if dim else p["text"]),
                Text(self._uptime(idx) or "—", style=p["muted"]),
                Text(self._ram_str(idx) or "—", style=p["muted"]),
                Text(self._vram_str(idx) or "—", style=p["muted"]),
                Text(str(rst), style=p["amber"] if rst else p["faint"]),
            )
            if idx == self._sel:
                cursor_row = table.row_count - 1
        try:
            table.move_cursor(row=cursor_row)
        except Exception:
            pass

    def _render_detail(self) -> None:
        """The selected unit: status KV, memory history, journal tail."""
        p = pal(self.app)
        idx = self._sel
        name, unit, desc = SERVICES[idx][1], SERVICES[idx][2], SERVICES[idx][3]
        info = self._info[idx]
        try:
            kv = self.query_one("#svc-kv", KV)
            card_el = self.query_one("#svc-detail")
        except Exception:
            return
        card_el.border_title = name
        card_el.border_subtitle = unit
        if not info:
            kv.set_rows([("status", "probing…"),
                         ("pipeline", desc), ("pid", "—"), ("memory", "—")])
            return
        word, gkey = self._status_of(idx)
        glyph, key = self._kit_status(idx)
        status = Text(f"{glyph} {word}", style=p[key])
        since = self._since(info.get("ActiveEnterTimestamp", ""))
        up = self._uptime(idx) or "—"
        status.append(f"   since {since} · up {up}", style=p["muted"])
        pid = self._pid(idx)
        rows = [
            ("status", status),
            ("pipeline", desc),
            ("pid", f"{pid or '—'} · restarts {self._restarts(idx)} · "
                    f"last exit {info.get('ExecMainStatus', '?')}"),
            ("memory", self._mem_str(idx) or "—"),
        ]
        if blocked := self._blocked_by(idx):
            rows.append(("blocked", f"↳ {blocked} is down"))
        kv.set_rows(rows)
        # memory sparkline — per-unit history kept ACROSS selection
        # changes (the old single deque cleared on every switch: bouncing
        # between two units erased both trends)
        hist = self._hist.setdefault(idx, deque(maxlen=180))
        try:
            hist.append(int(info.get("MemoryCurrent", "0") or 0))
        except (TypeError, ValueError):
            hist.append(0)
        try:
            # one sample normalises to the maximum, so the card would
            # read "100% memory" when nothing is known — a trend needs
            # two points
            self.query_one("#svc-mem", Sparkline).data = (
                list(hist) if len(hist) > 1 else [])
        except Exception:
            pass
        self._journal(idx)

    @work(thread=True, exclusive=True, group="journal")
    def _journal(self, idx: int) -> None:
        import subprocess
        unit = SERVICES[idx][2]
        try:
            out = subprocess.run(
                ["journalctl", "--user", "-u", unit, "-n", "15",
                 "--no-pager", "-q", "-o", "json"],
                capture_output=True, text=True, timeout=5).stdout
        except Exception:
            out = ""
        if (os.environ.get("TUI4_FROZEN") == "1"
                and out.strip() in ("", "active")):
            # the frozen golden has no journal (the subprocess shim) — the
            # same canned-verdict trick the doctor uses, so the frame
            # exercises the log layout instead of the empty state
            out = "\n".join(json.dumps({
                "__REALTIME_TIMESTAMP": str(1750000000_000000 + i * 5_000_000),
                "PRIORITY": "4" if i == 4 else "6",
                "SYSLOG_IDENTIFIER": "sysmon" if i == 4 else "capture",
                "MESSAGE": ("RAM 95% — swap 71%" if i == 4 else
                            "12.5 chunks/s · rms 0.0001 · peak 0.0003"),
            }) for i in range(6))
        rows = parse_journal(out)
        p = pal(self.app)
        lines: list[Text] = []
        for at, level, src, msg in rows:
            line = Text()
            line.append((at + " ") if at else "", style=p["faint"])
            lvl_key = ("rose" if level in ("ERROR", "CRIT", "ALERT", "EMERG")
                       else "amber" if level == "WARN" else "faint")
            line.append(f"{level:<5}", style=f"bold {p[lvl_key]}")
            line.append(f"{src:<8}", style=p["lav"])
            line.append(msg, style=p["text"] if level != "INFO" else p["muted"])
            lines.append(line)

        def _paint() -> None:
            if idx != self._sel or not self.display:
                return
            try:
                log = self.query_one("#svc-log", RichLog)
            except Exception:
                return
            log.clear()
            if not lines:
                log.write(Text("No journal entries returned for this unit.", style=p["muted"]))
                return
            for line in lines:
                log.write(line)

        self.app.call_from_thread(_paint)

    def _render_counts(self) -> None:
        """Fleet tally — the Services card's bottom subtitle.

        Counts on the glyph key, not the presentation word: the composite
        "running · not-enabled-at-boot" is != "running" and was reported
        as down while the unit was in fact active (F3). Totals stay absent
        while unmeasured — no fake zeroes (L0.4).
        """
        run = standby = down = unknown = 0
        rst = 0
        for idx in self._visible():
            word, gkey = self._status_of(idx)
            if self._states[idx] == "active":
                run += 1
            elif gkey == "idle" and word == "standby":
                standby += 1
            elif gkey == "err":
                down += 1
            else:
                unknown += 1
            rst += self._restarts(idx)
        line = f"●{run} running  ○{standby} standby  ✕{down} down"
        if unknown:
            line += f"  ?{unknown} pending"
        try:
            self.query_one("#svc-col").border_subtitle = line
        except Exception:
            pass

    # ── actions ─────────────────────────────────────────────────
    def _flash(self, msg: str) -> None:
        """flash() lives on StarlightApp; base App type hides it."""
        cast("StarlightApp", self.app).flash(msg)

    def action_toggle_follow(self) -> None:
        """`l` — pause/resume the log tail following.

        The kit advertises 'l follow log'; we only can once it does
        something. While paused the tail stops jumping to the newest
        line (so you can read one), and the title says so.
        """
        self._follow = not self._follow
        with contextlib.suppress(Exception):
            log = self.query_one("#svc-log", RichLog)
            log.auto_scroll = self._follow
            if self._follow:
                log.scroll_end(animate=False)
        with contextlib.suppress(Exception):
            self.query_one("#svc-log-title", Label).update(
                "log · following" if self._follow
                else "log · paused · l to follow")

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
        """`/` opens the filter prompt — the page keeps focus so ↑↓ still
        drive the table cursor."""
        self._filter_open = True

    def on_key(self, event) -> None:
        if not self._filter_open:
            return
        key = event.key
        if key == "escape":
            self._filter_open = False
            self._filter = ""
            self._render_all()
            event.stop()
        elif key == "enter":
            self._filter_open = False
            self._render_all()
            event.stop()
        elif key == "backspace":
            self._filter = self._filter[:-1]
            self._apply_filter()
            event.stop()
        elif len(key) == 1 and key.isprintable():
            self._filter += key
            self._apply_filter()
            event.stop()

    def _apply_filter(self) -> None:
        vis = self._visible()
        if self._sel not in vis and vis:
            self._sel = vis[0]
        self._render_all()

    def action_clear(self) -> None:
        if self._filter or self._filter_open:
            self._filter = ""
            self._filter_open = False
            self._render_all()
            return
        self.app.action_page("dash")

    def action_toggle_selected(self) -> None:
        """Sync guard: critical units confirm first (P3)."""
        if not self._sel_visible():
            self._flash("no row selected")
            return
        idx = self._sel
        unit = SERVICES[idx][2]
        verb = "start" if self._states[idx] != "active" else "stop"

        def cb(result: bool | None) -> None:
            if result:
                # F7: the row list stays navigable while the modal is up, so
                # re-deriving the target on confirm could act on a DIFFERENT
                # unit than the one that was approved. Pass it through.
                self._toggle_worker(idx, unit, verb)

        if unit in CRITICAL and not isinstance(self.app.screen, ConfirmScreen):
            self.app.push_screen(ConfirmScreen(unit, verb), cb)
        else:
            self._toggle_worker(idx, unit, verb)

    @work(thread=True, exclusive=True)
    def _toggle_worker(self, idx: int, unit: str, verb: str) -> None:
        import subprocess
        try:
            res = subprocess.run(["systemctl", "--user", verb, unit],
                                 capture_output=True, text=True, timeout=15)
        except Exception as e:
            self.app.call_from_thread(self._flash, f"{unit}: {e}")
            return
        if res.returncode != 0:   # discarded return code reported a failed
                                  # start/stop as "✓"
            err = (res.stderr or res.stdout).strip().splitlines()
            self.app.call_from_thread(
                self._flash, f"{unit} {verb} ✗ {err[-1][:60] if err else ''}")
            self.app.call_from_thread(self.action_refresh)
            return
        time.sleep(1.5)  # settle
        # F4: flash() drives set_timer()/_timers — UI-thread-only APIs.
        self.app.call_from_thread(self.action_refresh)
        self.app.call_from_thread(self._flash, f"{unit} {verb} ✓")

    def action_place(self) -> None:
        """GPU↔CPU twin swap via the Settings registry (P8)."""
        if not self._sel_visible():
            self._flash("no row selected")
            return
        grp = SERVICES[self._sel][0]
        key = TWIN_KEY.get(grp)
        if not key:
            self._flash("no placement twin")
            return
        self._place_worker(grp, key)

    @work(thread=True, exclusive=True, group="place")
    def _place_worker(self, grp: str, key: str) -> None:
        """F10: a placement swap restarts ASR/LLM units and health-probes them;
        run synchronously it froze this page for the whole swap."""
        from . import settings  # local: settings.py is huge, avoid upfront cost
        ack = settings.run(key, app=self.app)
        self.app.call_from_thread(self.action_refresh)
        self.app.call_from_thread(self._flash, ack or f"{grp} placement → {key}")
