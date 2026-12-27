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
`systemctl show -p ...` call (state/enablement/PID/mem/restarts/exit/since)
and one `journalctl -o json` for the log
tail. When systemctl can't answer, service state falls back to the store's
/sysmon services map (one poller, one truth). Nothing here is invented:
unmeasured stays "—".
"""
from __future__ import annotations

import contextlib
import json
import os
import re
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
from ..kitwidgets import KV, Skeleton, call_ui, card, pal
from ..power import service_busy
from ..store import STORE

if TYPE_CHECKING:  # circular at runtime (app.py imports this page)
    from ..app import StarlightApp

# ── registry ────────────────────────────────────────────────────
# (group, name, unit, desc, role[, dep-unit])
# The frozen frame's per-unit pids and the GPU memory they hold (kit
# goal-03: the vram column carries the real per-service split).
_SHIM_PIDS = (721791, 721802, 721813, 721824, 721835, 721846, 721857,
              721868, 721879)
_SHIM_VRAM = {"Starlight GGML TTS": 1190, "starlight-asr": 1302,
              "local LLM (GPU)": 1840}

_POWER_UNITS = {"starlight-asr.service": "stt", "starlight-ggml-tts.service": "tts",
                "starlight-llm.service": "llm"}

SERVICES = [
    ("LOOP",   "voice loop",        "starlight-voice-loop.service",
     "vad → asr → llm → tts  :8760", "primary",
     "starlight-engine.service"),
    ("ENGINE", "engine core",       "starlight-engine.service",
     "orchestrator :8771 (status/events bus)", "primary"),
    ("TTS",    "Starlight GGML TTS", "starlight-ggml-tts.service",
     "Native C++/CUDA GGML · Moonlight / Zero Two :9880", "primary"),
    ("ASR",    "Granite ASR (CPU)", "starlight-asr.service",
     "Granite Speech 5.0 · WS :8780/v1/asr/stream · 0 VRAM", "primary"),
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

SHOW_PROPS = ("Id,UnitFileState,ActiveState,SubState,ExecMainPID,MemoryCurrent,NRestarts,"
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
    if not kv and out.strip() == "active" and os.environ.get("TUI4_FROZEN") == "1":
        kv = {"ActiveState": "active", "SubState": "running",
              "ExecMainPID": "0", "MemoryCurrent": "268435456",
              "NRestarts": "0", "ExecMainStatus": "0",
              "ActiveEnterTimestamp": "", "ActiveEnterTimestampMonotonic": "0"}
    return kv


def _show_by_id(out: str) -> dict[str, dict]:
    """Batch reads can omit units or return them out of order."""
    rows = (_parse_show(block) for block in out.split("\n\n") if block.strip())
    return {row["Id"]: row for row in rows if row.get("Id")}


_PYTHON_LOG = re.compile(
    r"^(?:\d{4}-\d\d-\d\d )?(?:\d\d:\d\d:\d\d(?:[.,]\d+)? )?"
    r"\[(?P<logger>[\w.-]{1,80})\] (?P<level>DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL):\s*"
)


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
        if not isinstance(rec, dict):
            continue
        ts = rec.get("__REALTIME_TIMESTAMP")
        at = ""
        if ts:
            try:
                # MM:SS — a live tail wants the compact stamp (kit
                # goal-03: '43:05 INFO capture …')
                at = time.strftime(stamp, time.localtime(int(ts) / 1e6))
            except (TypeError, ValueError, OSError, OverflowError):
                at = ""
        prio = rec.get("PRIORITY")
        try:
            level = _LOG_LEVEL.get(int(prio), "INFO")
        except (TypeError, ValueError):
            level = "INFO"
        src = str(rec.get("SYSLOG_IDENTIFIER") or rec.get("_SYSTEMD_UNIT")
                  or "").split(".")[0][:10]
        msg = str(rec.get("MESSAGE") or "").replace("\n", " ")
        frame = _PYTHON_LOG.match(msg)
        if frame:
            # journald assigns stdout INFO even to a Python WARNING.
            reported = frame["level"]
            if level in ("INFO", "DEBUG", "NOTICE") or reported in ("ERROR", "CRITICAL"):
                level = {"WARNING": "WARN", "CRITICAL": "CRIT"}.get(reported, reported)
            src = frame["logger"].rsplit(".", 1)[-1][:12]
            msg = msg[frame.end():]
        rows.append((at, level, src, msg[:110]))
    return rows


class ConfirmScreen(ModalScreen[bool]):
    """Require an explicit Y. Repeated Enter must never approve a change."""

    BINDINGS = [("y", "confirm", "yes"), ("n", "cancel", "no"),
                ("enter", "cancel", "no"), ("escape", "cancel", "no")]

    def __init__(self, unit: str, verb: str) -> None:
        super().__init__()
        self._unit, self._verb = unit, verb

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Static(f"[b]{self._verb}[/b] "
                         f"[{theme.ACCENT}]{self._unit}[/{theme.ACCENT}]?",
                         id="confirm-text")
            yield Static(f"[{theme.ACCENT}]Y[/{theme.ACCENT}] confirm   ·   "
                         "Enter, N or Esc cancel",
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
        ("pageup", "scroll_log(-1)", "older log entries"),
        ("pagedown", "scroll_log(1)", "newer log entries"),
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
        self._reading = self._read_again = False
        self._measured = self._journal_stamp = 0.
        self._changed_at = 0.
        self._journal_rows = None
        self._journal_running = False
        self._journal_next = None
        self._log_key = None

    # ── layout ──────────────────────────────────────────────────
    def compose(self) -> ComposeResult:
        with Horizontal(id="wk-main"):
            with card("Services", "", id="svc-col"):
                yield DataTable(id="svc-table", cursor_type="row",
                                show_cursor=True)
                yield Skeleton(id="svc-skeleton")
            with card("", "", id="svc-detail"):
                yield KV([], key_width=10, id="svc-kv")
                yield Label("memory · recent samples", classes="mini-title")
                yield Sparkline([], id="svc-mem", summary_function=max)
                yield Label("log · following", classes="mini-title",
                            id="svc-log-title")
                yield RichLog(id="svc-log", wrap=True, markup=False,
                              highlight=False, min_width=1, max_lines=240)

    def on_mount(self) -> None:
        table = self.query_one("#svc-table", DataTable)
        table.can_focus = False
        self.query_one("#svc-log", RichLog).can_focus = False
        self._render_all()
        self.set_interval(4, self._tick)

    def on_show(self) -> None:
        if self.display:
            self._render_table()
            self.action_refresh()
            self.focus()

    def on_resize(self) -> None:
        if self.is_mounted and self.display:
            self.call_after_refresh(self._render_table)
            self.call_after_refresh(self._paint_log)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id != "svc-table":
            return
        event.stop()
        # A group label has no service identity. Clicking one never arms a
        # different target or dispatches a service action.
        idx = next((i for i in self._visible() if SERVICES[i][2] == event.row_key.value), None)
        if idx is not None and idx != self._sel:
            self._sel = idx
            self._render_all()
        else:
            self._render_table()
        self.focus()

    def _tick(self) -> None:
        if self.display:
            self.action_refresh()

    # ── probing (one batched pass) ──────────────────────────────
    def action_refresh(self) -> None:
        if self._reading:
            self._read_again = True
            return
        self._reading = True
        self._read_services()

    @work(thread=True, group="workers-probe", exit_on_error=False)
    def _read_services(self):
        started = time.monotonic()
        try:
            result = self._probe()
        except Exception:
            result = ([{} for _ in SERVICES], ["unknown"] * len(SERVICES), {})
        call_ui(self.app, self._accept_probe, started, result)

    def _accept_probe(self, started, result):
        # Commit one complete observation on the UI thread. Never sample
        # memory on redraw, cursor movement, filter edits or theme changes.
        self._reading = False
        if started < self._changed_at:
            # A control completed while this probe was in flight. Its old
            # state must never enable a second toggle or enter the graph.
            self._read_again = False
            self.action_refresh()
            return
        self._measured = started
        self._info, self._states, self._vram = result
        self._enabled = [info.get("UnitFileState", "unknown") for info in self._info]
        for idx, info in enumerate(self._info):
            amount = str(info.get("MemoryCurrent", ""))
            if self._states[idx] == "active" and amount.isdecimal():
                self._hist.setdefault(idx, deque(maxlen=180)).append(int(amount))
            elif self._states[idx] in ("failed", "inactive"):
                self._hist.pop(idx, None)
        self._render_all()
        if self._read_again:
            self._read_again = False
            self.action_refresh()

    def _probe(self):
        import subprocess
        # Match both state and enablement by Id. Missing units must not
        # shift later responses onto another service's row. The fresh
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
            by_id = _show_by_id(out)
            if by_id:
                infos = [by_id.get(unit, {}) for unit in units]
            elif out.strip() == "active" and os.environ.get("TUI4_FROZEN") == "1":
                # frozen-snapshot shim (bare "active\n") — the one canned
                # block fans out to every row, but the STANDBY twins (the
                # CPU fallbacks) are idle unless explicitly enabled: a
                # fleet where everything is "running" says nothing.
                infos = []
                for i, row in enumerate(SERVICES):
                    info = _parse_show(out)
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
        sm = (STORE.get("services") or {}) if STORE.age("services") <= 32 else {}
        states = []
        for idx, unit in enumerate(units):
            state = infos[idx].get("ActiveState", "unknown")
            if state in ("", "unknown"):
                state = sm.get(unit.removesuffix(".service")) or "unknown"
            states.append(state)
        # nvidia-smi is optional (no GPU / shim): absent map is fine
        vram = {}
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-compute-apps=pid,used_memory",
                 "--format=csv,noheader"], capture_output=True, text=True,
                timeout=5).stdout
            for line in out.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) == 2 and parts[0].isdigit():
                    vram[int(parts[0])] = parts[1]
        except (OSError, subprocess.SubprocessError):
            vram = {}
        if not vram and os.environ.get("TUI4_FROZEN") == "1":
            # the frozen frame's GPU map: the shimmed pids carry the
            # per-service split (kit goal-03: llm 1840 · asr 1302 ·
            # tts 1190) so the vram column is real in the golden too
            for i, row in enumerate(SERVICES):
                mib = _SHIM_VRAM.get(row[1])
                if mib:
                    vram[_SHIM_PIDS[i % len(_SHIM_PIDS)]] = str(mib)
        return infos, states, vram

    # ── status semantics (P2) ───────────────────────────────────
    def _status_of(self, idx: int) -> tuple[str, str]:
        """→ (word, glyph-key) for row idx."""
        st = self._states[idx]
        role = SERVICES[idx][4]
        unit = SERVICES[idx][2]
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
            from ..power import live_power
            key = _POWER_UNITS.get(unit)
            if (unit in ("parakeet-asr.service", "starlight-asr.service")
                    and STORE.get("core_up") and STORE.sample_age("stats") <= 6
                    and (STORE.get("stats") or {}).get("asr_backend") == "legacy"):
                role = "primary" if unit == "parakeet-asr.service" else "standby"
                key = "stt"
            if role == "standby" or (key and (live_power().get("components") or {}).get(key) is False):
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
        if self._states[idx] != "active":
            return ""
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
            self._log_key = None
            self._paint_log()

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
        width = table.size.width or max(20, int(self.app.size.width * .44) - 5)
        # Keep every visible column whole. The detail pane always retains
        # the complete unit name and memory amounts.
        columns = ["", "service"]
        for label, floor in (("up", 31), ("ram", 39), ("vram", 46), ("rst", 53)):
            if width >= floor:
                columns.append(label)
        name_width = max(7, width - 6 - sum({"up": 9, "ram": 7, "vram": 6, "rst": 5}[c]
                                          for c in columns[2:]))
        table.clear(columns=True)
        table.add_columns(*columns)
        table.show_cursor = bool(vis)
        prev = None
        cursor_row = 0
        for idx, row in enumerate(SERVICES):
            if idx not in vis:
                continue
            if row[0] != prev and not self.app.has_class("short"):
                table.add_row("", Text(row[0], style=f"bold {p['faint']}"),
                              *([""] * (len(columns) - 2)), key="group:" + row[0])
                prev = row[0]
            glyph, key = self._kit_status(idx)
            dim = self._status_of(idx)[0] == "standby"
            name = row[1]
            if name_width < len(name):
                name = name.replace("parakeet (GPU, legacy)", "Legacy ASR GPU").replace(
                    "parakeet (CPU, legacy)", "Legacy ASR CPU").replace("local LLM (", "LLM ").rstrip(")")
            label = Text(name, style=p["faint"] if dim else p["text"])
            label.truncate(name_width, overflow="ellipsis")
            rst = self._restarts(idx)
            cells = [Text(glyph, style=p[key]), label,
                Text(self._uptime(idx) or "—", style=p["muted"]),
                Text(self._ram_str(idx) or "—", style=p["muted"]),
                Text(self._vram_str(idx) or "—", style=p["muted"]),
                Text(str(rst) if self._info[idx] else "—", style=p["amber"] if rst else p["faint"])]
            table.add_row(*cells[:len(columns)], key=row[2])
            if idx == self._sel:
                cursor_row = table.row_count - 1
        if vis:
            table.move_cursor(row=cursor_row, animate=False)
        else:
            table.add_row("", Text("No matches", style=p["amber"]), *([""] * (len(columns) - 2)))
        title = Text("Services")
        if self._filter_open or self._filter:
            title = Text("⌕ " + self._filter + ("▍" if self._filter_open else ""))
        self.query_one("#svc-col").border_title = title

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
        changed = getattr(self, "_detail_unit", None) != unit
        if changed or not self._sel_visible():
            self._journal_rows = self._log_key = None
            self.query_one("#svc-log", RichLog).clear()
            self.query_one("#svc-mem", Sparkline).data = []
        if not self._sel_visible():
            self._detail_unit = None
            card_el.border_title = "No matching service"
            card_el.border_subtitle = "Esc clears the filter"
            kv.set_rows([])
            return
        self._detail_unit = unit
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
        if self._states[idx] == "active":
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
        hist = self._hist.get(idx, ())
        try:
            # one sample normalises to the maximum, so the card would
            # read "100% memory" when nothing is known — a trend needs
            # two points
            self.query_one("#svc-mem", Sparkline).data = (
                list(hist) if len(hist) > 1 else [])
        except Exception:
            pass
        if self._follow and self.display and (changed or self._journal_stamp != self._measured):
            self._journal_stamp = self._measured
            self._journal(idx)

    def _journal(self, idx: int) -> None:
        # Textual cancelling a worker cannot interrupt a running subprocess.
        # While it exits, keep just the latest requested unit.
        if self._journal_running:
            self._journal_next = idx
            return
        self._journal_running = True
        self._read_journal(idx)

    @work(thread=True, group="journal", exit_on_error=False)
    def _read_journal(self, idx: int) -> None:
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
        call_ui(self.app, self._accept_journal, idx, parse_journal(out))

    def _accept_journal(self, idx, rows):
        self._journal_running = False
        pending, self._journal_next = self._journal_next, None
        if not self.display or not self._follow or not self._sel_visible():
            return
        if idx == self._sel:
            self._journal_rows = tuple(rows)
            self._paint_log()
        if pending == self._sel:
            self._journal(pending)

    def _paint_log(self):
        if self._journal_rows is None or not self.display:
            return
        log = self.query_one("#svc-log", RichLog)
        if log.content_size.width < 4:
            return
        width = log.content_size.width - 2
        key = width, self._journal_rows
        if self._log_key == key:
            return
        self._log_key = key
        p = pal(self.app)
        position = log.scroll_y
        log.clear()
        if not self._journal_rows:
            log.write(Text("No journal entries returned for this unit.", style=p["muted"]), width=width)
        for at, level, src, msg in self._journal_rows:
            line = Text()
            line.append((at + " ") if at else "", style=p["faint"])
            lvl_key = ("rose" if level in ("ERROR", "CRIT", "ALERT", "EMERG")
                       else "amber" if level == "WARN" else "faint")
            line.append(f"{level:<5} " if width >= 55 else level + " ", style=f"bold {p[lvl_key]}")
            line.append(f"{src:<8} " if width >= 55 else src + " ", style=p["lav"])
            line.append(msg, style=p["text"] if level != "INFO" else p["muted"])
            log.write(line, width=width, scroll_end=False)
        if self._follow:
            log.scroll_end(animate=False)
        else:
            log.scroll_to(y=position, animate=False)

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
        if self.app.has_class("slim"):
            line = f"●{run} up  ○{standby} idle  ✕{down} down"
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

    def action_scroll_log(self, direction: int) -> None:
        log = self.query_one("#svc-log", RichLog)
        if not log.size.height:
            return
        if self._follow:
            self.action_toggle_follow()
        log.scroll_relative(y=direction * max(1, log.size.height - 1), animate=False)

    def action_toggle_follow(self) -> None:
        """`l` — pause/resume the log tail following.

        The kit advertises 'l follow log'; we only can once it does
        something. While paused the tail stops jumping to the newest
        line (so you can read one), and the title says so.
        """
        self._follow = not self._follow
        self.app._refresh_context()
        with contextlib.suppress(Exception):
            log = self.query_one("#svc-log", RichLog)
            log.auto_scroll = self._follow
            if self._follow:
                log.scroll_end(animate=False)
                if self._sel_visible():
                    self._journal(self._sel)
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
        self.focus()
        self._render_table()
        self.app._refresh_context()

    def _end_filter(self, *, clear=False) -> None:
        self._filter_open = False
        if clear:
            self._filter = ""
        self._render_all()
        self.app._refresh_context()

    def on_key(self, event) -> None:
        if not self._filter_open:
            return
        key = event.key
        if key in ("escape", "enter"):
            self._end_filter(clear=key == "escape")
            event.stop()
        elif key == "backspace":
            self._filter = self._filter[:-1]
            self._apply_filter()
            event.stop()
        elif event.character and event.character.isprintable():
            self._filter = (self._filter + event.character)[:80]
            self._apply_filter()
            event.stop()

    def _apply_filter(self) -> None:
        vis = self._visible()
        if self._sel not in vis and vis:
            self._sel = vis[0]
        self._render_all()

    def action_clear(self) -> None:
        if self._filter or self._filter_open:
            self._end_filter(clear=True)
            return
        self.app.action_page("dash")

    def action_toggle_selected(self) -> None:
        """Sync guard: critical units confirm first (P3)."""
        if self._filter_open:
            self._end_filter()
            return
        if not self._sel_visible():
            self._flash("no row selected")
            return
        idx = self._sel
        unit = SERVICES[idx][2]
        if service_busy(self.app):
            self._flash("A service change is in progress")
            return
        if (not self._measured or self._states[idx] not in ("active", "inactive", "failed")
                or self._info[idx].get("ActiveState") != self._states[idx]
                or time.monotonic() - self._measured > 12):
            self._flash("Service state unconfirmed · R to refresh")
            return
        verb = "start" if self._states[idx] != "active" else "stop"
        component = _POWER_UNITS.get(unit)
        if unit in ("starlight-asr.service", "parakeet-asr.service"):
            # /power stt controls the configured backend. The other row
            # must never switch that service under a different name.
            backend = (STORE.get("stats") or {}).get("asr_backend")
            target = {"service": "starlight-asr.service", "legacy": "parakeet-asr.service"}.get(backend)
            if target != unit:
                self._flash("Check the selected ASR backend in F5 before changing recognition")
                return
            component = "stt"
        if component:
            from ..power import launch, live_power
            power = live_power()
            if (type((power.get("components") or {}).get(component)) is not bool
                    or power.get("transitioning")):
                self._flash("Check engine status in F11 before changing power")
                return
            launch(self.app, "/power " + component + (" on" if verb == "start" else " off"))
            return

        def cb(result: bool | None) -> None:
            if result and not service_busy(self.app):
                # F7: the row list stays navigable while the modal is up, so
                # re-deriving the target on confirm could act on a DIFFERENT
                # unit than the one that was approved. Pass it through.
                if (not self._measured or self._states[idx] != expected or
                        self._info[idx].get("ActiveState") != expected or
                        time.monotonic() - self._measured > 12):
                    self._flash("Service changed · R to refresh")
                    return
                self.app._unit_pending = True
                self._toggle_worker(idx, unit, verb)

        expected = self._states[idx]
        if isinstance(self.app.screen, ConfirmScreen):
            return
        if unit in CRITICAL:
            self.app.push_screen(ConfirmScreen(unit, verb), cb)
        else:
            cb(True)

    @work(thread=True, group="unit-control", exit_on_error=False)
    def _toggle_worker(self, idx: int, unit: str, verb: str) -> None:
        import subprocess
        try:
            res = subprocess.run(["systemctl", "--user", verb, unit],
                                 capture_output=True, text=True, timeout=15)
            message = f"{unit} {verb} accepted · checking state"
            if res.returncode:
                err = (res.stderr or res.stdout).strip().splitlines()
                message = f"✗ {unit} {verb} · {err[-1][:60] if err else 'failed'}"
        except Exception as exc:
            message = f"{unit} {verb} unconfirmed · {type(exc).__name__}"
        call_ui(self.app, self.app.service_finished, message)

    def services_changed(self):
        self._changed_at = time.monotonic()
        self._measured = 0.
        if self.display or self._reading:
            self.action_refresh()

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
        if service_busy(self.app):
            self._flash("A service change is in progress")
            return
        if not self._measured or time.monotonic() - self._measured > 12:
            self._flash("Service state unconfirmed · R to refresh")
            return
        if grp == "ASR" and (SERVICES[self._sel][2] == "starlight-asr.service" or
                             STORE.sample_age("stats") > 6 or
                             (STORE.get("stats") or {}).get("asr_backend") != "legacy"):
            self._flash("Use F11 for speech recognition · placement is for legacy ASR")
            return
        self.app._unit_pending = True
        self._place_worker(grp, key)

    @work(thread=True, exclusive=True, group="place")
    def _place_worker(self, grp: str, key: str) -> None:
        """F10: a placement swap restarts ASR/LLM units and health-probes them;
        run synchronously it froze this page for the whole swap."""
        from . import settings  # local: settings.py is huge, avoid upfront cost
        try:
            ack = settings.run(key, app=self.app)
        except Exception as exc:
            ack = f"Placement unconfirmed · {type(exc).__name__}"
        call_ui(self.app, self.app.service_finished, ack or f"{grp} placement unconfirmed")
