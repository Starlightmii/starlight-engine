"""Explicit, persistent owner choices for engine approvals."""
from __future__ import annotations

import asyncio

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from ..desktop import access, terminal
from ..runtime_control import post_config
from .approval_review import ApprovalReview


class ApprovalSettings(ModalScreen):
    BINDINGS = [Binding("escape", "back", "Done", priority=True)]
    CSS = """
    ApprovalSettings {align: center middle; background: $background 75%;}
    #access-panel {width: 92%; max-width: 88; height: 90%; max-height: 34; border: round $accent; padding: 1 2; background: $surface;}
    #access-scroll {height: 1fr; min-height: 3;}
    #access-status, #access-note {height: auto; margin-bottom: 1;}
    #access-note {max-height: 3;}
    #access-choices {height: auto;}
    #access-choices Button {width: 100%; margin-bottom: 1;}
    #access-buttons {height: 3;}
    #access-buttons Button {width: 1fr; margin-right: 1;}
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="access-panel") as panel:
            panel.border_title = "Approval settings"
            with VerticalScroll(id="access-scroll"):
                yield Static(id="access-status", markup=False)
            with Vertical(id="access-choices"):
                yield Button("Ask · review host actions", id="access-ask")
                yield Button("Full system access · all approved", id="access-full")
            yield Static(id="access-note", markup=False)
            with Horizontal(id="access-buttons"):
                yield Button("Review pending", id="access-review")
                yield Button("Done", id="access-done")

    def on_mount(self):
        self.busy = False
        self.refresh_state()
        self.set_interval(1, self._tick)
        self.query_one("#access-done").focus()

    def _tick(self):
        if not self.busy:
            self.refresh_state()

    def refresh_state(self, notice=None):
        policy = access.status()
        body = Text()
        body.append("Current: " + policy["label"] + "\n\n", style="bold")
        body.append("Ask: review the exact command in F9 or here, then approve or reject it.\n\n")
        body.append("Full system access: requested tools run on this computer without engine approval prompts, using your Linux account permissions.\n\n")
        body.append("The choice is saved and applies to the next tool action. It does not change sudo or your Linux account permissions.")
        self.query_one("#access-status", Static).update(body)
        for key, mode in (("access-ask", "ask"), ("access-full", "system")):
            button = self.query_one("#" + key, Button)
            button.variant = "primary" if policy["mode"] == mode else "default"
        try:
            count = len(terminal.pending())
            label = "Review pending" + (f" ({count})" if count else "")
        except (OSError, ValueError, RuntimeError):
            label = "Review pending"
        self.query_one("#access-review", Button).label = label
        if notice is not None:
            self.query_one("#access-note", Static).update(notice)

    def action_back(self):
        if not self.busy:
            self.dismiss(access.mode())

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        if self.busy:
            return
        key = event.button.id
        if key == "access-done":
            self.action_back()
        elif key == "access-review":
            self.app.push_screen(ApprovalReview(), lambda _: self.refresh_state())
        elif key in ("access-ask", "access-full"):
            self.busy = True
            for button in self.query(Button):
                button.disabled = True
            self.run_worker(self._save("ask" if key == "access-ask" else "system"))

    async def _save(self, selected):
        try:
            receipt = await asyncio.to_thread(post_config, {"execution_access": selected})
            effective = access.mode()
            if (receipt.get("persisted") is not True
                    or receipt.get("changed", {}).get("execution_access") != selected
                    or effective != selected):
                raise ValueError("The saved choice could not be verified")
        except (OSError, ValueError, RuntimeError):
            note = "Save unconfirmed. Check the current setting above before trying again."
        else:
            note = "Saved " + access.MODES[effective] + "."
            try:
                if terminal.pending():
                    note += " Existing pending commands still need their own review."
            except (OSError, ValueError, RuntimeError):
                note += " Pending commands could not be read."
        self.busy = False
        if self.is_mounted:
            for button in self.query(Button):
                button.disabled = False
            self.refresh_state(note)
