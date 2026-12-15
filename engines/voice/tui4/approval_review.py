"""Local-only review. The live activity feed never supplies executable input."""
from __future__ import annotations

import asyncio
import time

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from ..desktop import terminal


class ApprovalReview(ModalScreen):
    BINDINGS = [Binding("escape", "back", "Back", priority=True)]
    CSS = """
    ApprovalReview {align: center middle; background: $background 75%;}
    #review-panel {width: 94%; max-width: 112; height: 90%; border: round $warning; padding: 0 1; background: $surface;}
    #review-scroll {height: 1fr; margin: 1 0;}
    #review-body {height: auto;}
    #review-buttons {height: 3;}
    #review-buttons Button {width: 1fr; min-width: 7; margin-right: 1;}
    #review-note {height: auto; max-height: 3;}
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="review-panel") as panel:
            panel.border_title = "Host commands · local review"
            yield Static(id="review-heading", markup=False)
            with VerticalScroll(id="review-scroll"):
                yield Static(id="review-body", markup=False)
            yield Static(id="review-note", markup=False)
            with Horizontal(id="review-buttons"):
                yield Button("Back", id="review-back")
                yield Button("Next", id="review-next")
                yield Button("Deny", id="review-deny", variant="error")
                yield Button("Approve", id="review-approve", variant="warning")
                yield Button("Review in terminal", id="review-admin-terminal", variant="warning")

    def on_mount(self):
        self.busy = False
        self.index = 0
        self.refresh_items()

    def refresh_items(self, notice=""):
        try:
            self.items = terminal.pending()
        except (OSError, ValueError, RuntimeError):
            self.items = []
            notice = "Could not read local approvals."
        self.index %= max(len(self.items), 1)
        item = self.items[self.index] if self.items else None
        title = "No pending commands"
        body = Text()
        if item:
            expires = time.strftime("%H:%M:%S", time.localtime(item["expires"]))
            title = f'{self.index+1}/{len(self.items)}   {item["id"]}   Expires {expires}'
            body.append("Working directory\n", style="bold")
            body.append(item["cwd"] + "\n\n")
            body.append("Exact host command\n", style="bold")
            body.append(item["command"])
            if item.get("admin_review"):
                body.append("\n\nAdministrative proposal. Open Review in terminal, or run:\n"
                            + "starlight desktop approve " + item["id"]
                            + "\nReview the exact command, confirm it, and authenticate through sudo. Opening a review does not approve it.", style="yellow")
            else:
                body.append("\n\nRuns as your Linux user. It can change files and use the network.", style="yellow")
        self.query_one("#review-heading", Static).update(title)
        self.query_one("#review-body", Static).update(body)
        self.query_one("#review-note", Static).update(notice)
        self.query_one("#review-scroll", VerticalScroll).scroll_home(animate=False)
        admin=bool(item and item.get("admin_review"))
        self.query_one("#review-approve",Button).display=not admin
        self.query_one("#review-admin-terminal",Button).display=admin
        for button in self.query(Button):
            button.disabled = (button.id != "review-back" and not item
                               or button.id == "review-next" and len(self.items) < 2
                               or button.id == "review-approve" and admin
                               or button.id == "review-admin-terminal" and not admin)
        self.query_one("#review-back").focus()

    def action_back(self):
        if not self.busy:
            self.dismiss()

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        if self.busy:
            return
        key = event.button.id
        if key == "review-back":
            self.action_back()
        elif key == "review-next":
            self.index += 1
            self.refresh_items()
        elif key == "review-admin-terminal" and self.items:
            item=self.items[self.index]
            if not item.get("admin_review"):
                return
            self.busy=True
            for button in self.query(Button):button.disabled=True
            self.run_worker(self._open_admin_review(item))
        elif key in ("review-approve", "review-deny") and self.items:
            self.busy = True
            for button in self.query(Button):
                button.disabled = True
            self.query_one("#review-note", Static).update("Processing…")
            self.run_worker(self._decide(self.items[self.index], key == "review-approve"))

    async def _open_admin_review(self,item):
        try:
            await asyncio.to_thread(terminal.open_admin_review_terminal,item["id"])
            note="Terminal review requested. No administrative command has been approved."
        except (OSError,ValueError,RuntimeError,KeyError,TypeError):
            note="Open your own terminal: starlight desktop approve "+item["id"]
        self.busy=False
        if self.is_mounted:
            self.refresh_items(note)

    async def _decide(self, item, approve):
        try:
            receipt = await asyncio.to_thread(terminal.decide, item, approve)
            note = f'{item["id"]} · {receipt["status"]}'
            if receipt.get("returncode") is not None:
                note += f' · exit {receipt["returncode"]}'
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            note = "Command unavailable, expired, changed or interrupted. Check its status."
        self.busy = False
        if self.is_mounted:
            self.refresh_items(note)
