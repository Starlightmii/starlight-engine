"""F11 owner controls. Reads are independent of the longer model transitions."""
from __future__ import annotations

import time

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static

from . import power, theme
from .engine import ENGINE
from .kitwidgets import call_ui
from .store import STORE


MODES = {
    "boost": ("Boost", "Load recognition, the local model and speech. A cold start can take a minute."),
    "balanced": ("Balanced", "Pause recognition. Keep the local model and speech output loaded."),
    "power_save": ("Power Save", "Unload all three GPU services. Text may use your configured cloud route."),
}
COMPONENTS = {"stt": "Recognition", "llm": "Local model", "tts": "Speech"}


def _memory(value):
    return f"{value:,} MiB" if type(value) is int and value >= 0 else "—"


def _condition(row):
    if not row or type(row.get("enabled")) is not bool:
        return "○ Unknown", "muted"
    if row.get("enabled") is False:
        if (row.get("state") == "inactive" and row.get("pids") == []
                and row.get("result") == "success" and row.get("gpu_mib") == 0):
            return "○ Off", "muted"
        return "△ Check", "amber"
    if row.get("ready") is True:
        return "● Ready", "mint"
    if row.get("state") == "activating":
        return "◌ Loading", "cyan"
    if row.get("state") in ("inactive", "failed") or row.get("ready") is False:
        return "× Down", "rose"
    return "○ Unknown", "muted"


def _valid(status):
    """An unavailable or malformed report must never enable a blind toggle."""
    return (isinstance(status, dict) and type(status.get("ok")) is bool
            and isinstance(status.get("wake_lock"), dict)
            and type(status["wake_lock"].get("locked")) is bool
            and (isinstance(status.get("components"), dict)
                 or (not status["ok"] and "components" not in status))
            and (status.get("gpu") is None or isinstance(status["gpu"], dict))
            and (status.get("errors") is None or isinstance(status["errors"], list)))


class PowerPanel(ModalScreen):
    """Inspect first. Mode and component changes require an explicit Apply."""

    BINDINGS = [Binding("escape,f11", "back", "Close", priority=True),
                Binding("r", "refresh_status", "Refresh")]
    CSS = """
    PowerPanel { align: center middle; background: $background 75%; }
    #power-board {
        width: 94%; max-width: 84; height: 96%; max-height: 25;
        border: round $secondary 75%; background: $surface; padding: 0 2;
        border-title-style: bold; border-title-color: $secondary;
    }
    #power-scroll { height: 1fr; scrollbar-size: 1 1; }
    #power-reading { height: 2; content-align: left middle; }
    #power-board Horizontal { height: 3; }
    #power-board Button {
        min-width: 4; width: 1fr; height: 3; margin-right: 1; border: none;
        text-style: bold; background: $primary 10%; color: $text;
    }
    #power-board Button.current { background: $success 12%; color: $success; }
    #power-board Button:hover { background: $primary 22%; }
    #power-board Button.chosen { background: $secondary 25%; color: $secondary; }
    #power-board Button:focus { outline: tall $secondary; }
    #power-reading, #power-line, #power-wake, #power-feedback { color: $text-muted; }
    #power-line { height: auto; min-height: 2; margin-top: 1; }
    #power-wake { padding-top: 1; height: auto; color: $accent; }
    #power-board #power-phrase { width: 1fr; }
    #power-board #power-lock { width: 14; margin: 0; }
    #power-board #power-apply { background: $secondary 20%; color: $secondary; }
    #power-board #power-apply:disabled { background: $primary 5%; color: $text-muted; }
    #power-board #power-close { margin: 0; }
    #power-feedback { height: auto; min-height: 1; max-height: 3; }
    #power-board #power-components { height: 4; }
    #power-components Button { height: 4; }
    StarlightApp.short #power-board { padding: 0 1; }
    StarlightApp.short #power-line { margin-top: 0; }
    StarlightApp.short #power-wake { padding-top: 0; }
    StarlightApp.tiny #power-board { width: 100%; height: 100%; }
    """

    def __init__(self):
        super().__init__()
        self._reading = False
        self._serial = 0
        self._measured = None
        self._choice = None
        self._result = {}
        self._receipt = ""
        self._next_read = 0.
        self._read_started = 0.

    def compose(self) -> ComposeResult:
        with Vertical(id="power-board") as board:
            board.border_title = "✦  Power & wake lock"
            board.border_subtitle = "Tab to move · Enter to select · Esc to close"
            yield Static("Checking local engines…", id="power-reading", markup=False)
            with VerticalScroll(id="power-scroll"):
                with Horizontal(id="power-presets"):
                    for key, (name, _) in MODES.items():
                        yield Button(name, id="mode-" + key, disabled=True)
                with Horizontal(id="power-components"):
                    for key, name in COMPONENTS.items():
                        yield Button(name, id="unit-" + key, disabled=True)
                yield Static("", id="power-line", markup=False)
                yield Static("", id="power-wake", markup=False)
                with Horizontal(id="power-lock-row"):
                    yield Input(placeholder="Choose a spoken unlock phrase", password=True,
                                max_length=240, id="power-phrase", disabled=True)
                    yield Button("Lock", id="power-lock", disabled=True)
            yield Static("", id="power-feedback", markup=False)
            with Horizontal():
                yield Button("Apply", id="power-apply", disabled=True)
                yield Button("Refresh", id="power-refresh")
                yield Button("Close", id="power-close")

    def on_mount(self):
        self.query_one("#power-refresh").focus()
        self.action_refresh_status()
        self._paint()
        self.set_interval(1, self._tick)

    def _tick(self):
        if not self.is_mounted or self.app.screen is not self:
            return
        if time.monotonic() >= self._next_read and not self._reading:
            self.action_refresh_status()
        elif self._measured is not None and not self._reading:
            self._headline()

    def action_refresh_status(self):
        if self._reading:
            return
        self._reading = True
        self._serial += 1
        self._read_started = time.monotonic()
        self._read(self._serial)
        # A background refresh shouldn't change input focus, scroll position
        # or the selection. Buttons revalidate the draft before dispatch.
        self._headline()

    @work(thread=True, group="power-read", exit_on_error=False)
    def _read(self, serial):
        try:
            status = ENGINE.power_status()
        except Exception:
            status = None
        call_ui(self.app, self._received, serial, status)

    def _received(self, serial, status):
        if not self.is_mounted or serial != self._serial:
            return
        self._reading = False
        self._next_read = time.monotonic() + 15.
        if not _valid(status):
            self._result = {}
            self._measured = None
            self._choice = None
        else:
            self._result = status
            self._measured = self._read_started
            if self._choice and self._choice[0] == "component":
                _, key, target = self._choice
                if self._component(key).get("enabled") is not (not target):
                    self._choice = None
            if self._locked():
                self._choice = None
                self.query_one("#power-phrase", Input).value = ""
            if (not self._known_components() or self._busy()
                    or (self._choice == ("mode", status.get("mode")) and status["ok"])):
                self._choice = None
        self._paint()

    def _component(self, key):
        row = (self._result.get("components") or {}).get(key)
        return row if isinstance(row, dict) else {}

    def _known_components(self):
        return all(type(self._component(key).get("enabled")) is bool for key in COMPONENTS)

    def _locked(self):
        return (self._result.get("wake_lock") or {}).get("locked")

    def _busy(self):
        return bool(power.service_busy(self.app) or self._result.get("transitioning"))

    def _headline(self):
        p = theme.shell_pal(self.app)
        line = Text(no_wrap=True, overflow="ellipsis")
        status = self._result
        if self._reading and not status:
            line.append("◌  Checking local engines…", style=p["cyan"])
        elif not status:
            line.append("○  Status unavailable · Refresh to retry", style=p["amber"])
        else:
            label = ("SWITCHING" if self._busy() else "PARTIAL" if not status.get("ok") else
                     str(status.get("mode") or "unknown").replace("_", " ").upper())
            role = "amber" if label in ("SWITCHING", "PARTIAL") else "mint"
            line.append("◇  " + label, style="bold " + p[role])
            memory = _memory((status.get("gpu") or {}).get("starlight_mib"))
            age = max(0, int(time.monotonic() - self._measured))
            line.append(f"   {memory} VRAM", style=p["text"])
            line.append(f"   ·   {age}s ago" + ("  ◌" if self._reading else ""), style=p["muted"])
        self.query_one("#power-reading", Static).update(line)

    def _paint(self):
        self._headline()
        status = self._result
        locked = self._locked()
        lock_busy = bool(getattr(self.app, "_lock_pending", False))
        # A failed GPU/service probe must not strand a locked session.
        # Manual unlock uses the independently reported lock state.
        known = self._known_components()
        blocked = self._busy() or lock_busy or locked is not False or not known
        chosen = self._choice
        for key, (title, _) in MODES.items():
            button = self.query_one("#mode-" + key, Button)
            current = known and status.get("ok") and status.get("mode") == key and not self._busy()
            button.set_class(bool(current), "current")
            button.set_class(chosen == ("mode", key), "chosen")
            button.label = ("● " if current else "") + title
            button.disabled = bool(blocked)
        p = theme.shell_pal(self.app)
        for key, name in COMPONENTS.items():
            row = self._component(key)
            condition, color = _condition(row)
            button = self.query_one("#unit-" + key, Button)
            button.label = Text.assemble((name + "\n", "bold " + p["text"]),
                                         (condition + "\n", p[color]),
                                         (_memory(row.get("gpu_mib")), p["muted"]))
            button.set_class(bool(chosen and chosen[:2] == ("component", key)), "chosen")
            button.disabled = bool(blocked or type(row.get("enabled")) is not bool)
        line = "Choose a mode or a single engine, then Apply."
        if locked:
            line = "Speech and actions are paused until you unlock."
        elif self._busy():
            line = "Switching engines. You can close this panel while they load."
        elif not known:
            line = "Use F6 for diagnostics if the voice service is unavailable."
        elif chosen:
            if chosen[0] == "mode":
                line = MODES[chosen[1]][1]
            else:
                line = ("Start " if chosen[2] else "Stop ") + COMPONENTS[chosen[1]].lower() + " only."
        self.query_one("#power-line", Static).update(line)
        self.query_one("#power-apply", Button).disabled = bool(blocked or not chosen)
        field = self.query_one("#power-phrase", Input)
        field.display = not locked
        field.disabled = locked is not False or lock_busy or not known
        control = self.query_one("#power-lock", Button)
        control.label = "Unlock" if locked else "Lock"
        control.disabled = locked is None or lock_busy or (not known and not locked)
        wake = status.get("wake_lock") or {}
        muted = STORE.get("core_up") and STORE.sample_age("stats") <= 6 and (STORE.get("stats") or {}).get("mic_muted")
        if locked is None or (not known and not locked):
            hint = "Checking status…" if self._reading else "Status unavailable"
        elif locked:
            control.styles.width = "1fr"
            hint = ("Mic paused · unlock here" if muted else
                    "Manual unlock available" if wake.get("listener") == "unavailable" else
                    "Say your phrase or unlock here")
        else:
            control.styles.width = 14
            hint = ("Mic paused · manual unlock available" if muted else
                    "Anyone who says the phrase can unlock")
        self.query_one("#power-wake", Static).update(("☾  Locked" if locked else "☾  Wake lock") + "  ·  " + hint)
        errors = status.get("errors") or []
        note = (str(errors[0]) if errors else wake.get("notice")) or ""
        feedback = "  ·  ".join(dict.fromkeys(filter(None, (self._receipt, str(note)))))
        self.query_one("#power-feedback", Static).update(feedback or "R  Refresh status  ·  F6  Diagnostics after closing")

    def _fresh(self):
        if self._measured is None or time.monotonic() - self._measured > 20:
            self._receipt = "Checking current state. Review the result before applying."
            self.action_refresh_status()
            self._paint()
            return False
        return True

    def _apply(self, text):
        self._choice = None
        self._receipt = "Applying local control…"
        power.launch(self.app, text)
        self._paint()

    def power_finished(self, message):
        self._receipt = message
        # An old status read may have preceded the acknowledgement.
        self._reading = False
        self.action_refresh_status()

    def _lock_action(self):
        if self.query_one("#power-lock", Button).disabled or not self._fresh():
            return
        if self._locked():
            self._apply("/unlock")
            return
        field = self.query_one("#power-phrase", Input)
        phrase = field.value.strip()
        if not phrase or not any(c.isalnum() for c in phrase):
            self._receipt = "Enter a phrase with spoken words."
            self._paint()
            field.focus()
            return
        field.value = ""
        self._apply("/lock " + phrase)

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        self._lock_action()

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        if event.button.disabled:
            return
        name = event.button.id
        if name == "power-close":
            self.action_back()
        elif name == "power-refresh":
            self.action_refresh_status()
        elif name == "power-lock":
            self._lock_action()
        elif name == "power-apply" and self._choice and self._fresh():
            _, key, *target = self._choice
            suffix = "" if not target else " on" if target[0] else " off"
            self._apply("/power " + key + suffix)
        elif name.startswith(("mode-", "unit-")):
            group, key = name.split("-", 1)
            choice = (("mode", key) if group == "mode" else
                      ("component", key, not self._component(key)["enabled"]))
            current = event.button.has_class("current")
            self._choice = None if current or choice == self._choice else choice
            self._receipt = "Already active." if current else ""
            self._paint()

    def action_back(self):
        self._serial += 1
        self.query_one("#power-phrase", Input).value = ""
        self.dismiss()
