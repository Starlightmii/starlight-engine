"""Shared message controls for the dashboard and conversation."""
from __future__ import annotations

from textual import work
from textual.containers import Horizontal
from textual.widgets import Input, Static

from .engine import EngineOffline
from .kitwidgets import call_ui
from .persona import PERSONA
from .store import STORE


class Composer(Horizontal):
    """Leave the input without submitting, and keep the next draft during a POST."""

    BINDINGS = [("escape", "leave_input", "Keep draft"),
                ("ctrl+r", "recover", "Recover failed send")]

    pending = False
    failed = ""

    def on_mount(self):
        self.field = self.query_one(Input)
        self.submit = self.query_one(".send-action", Static)
        self._sync()

    def _sync(self):
        ready = bool(self.field.value.strip())
        self.submit.set_class(ready and not self.pending, "ready")
        self.submit.set_class(self.pending, "sending")
        self.submit.update("◌  Sending" if self.pending else "↵  Send" if ready else "/  Type")

    def on_input_changed(self, event):
        if hasattr(self, "field"):
            self._sync()

    def action_leave_input(self):
        self.screen.query_one("#page-dash" if self.id == "speak-bar" else "#page-chat").focus()

    def on_click(self, event):
        if event.button != 1 or event.widget is self.field:
            return
        event.stop()
        if event.widget is self.submit and self.field.value.strip() and not self.pending:
            self.field.call_later(self.field.action_submit)
        else:
            self.field.focus()

    def action_recover(self):
        if self.failed and not self.field.value.strip():
            self.field.value, self.failed = self.failed, ""
            self.field.cursor_position = len(self.field.value)
        elif self.failed:
            self.app.flash("Keep this draft or clear it before restoring")
        else:
            self.app.flash("No failed message to restore")

    def send(self, engine, text, *, speak):
        self.pending = True
        self._sync()
        self._deliver(engine, text, PERSONA.current.key, speak)

    @work(thread=True, group="composer-send")
    def _deliver(self, engine, text, persona, speak):
        request_id=None
        try:
            result = engine.chat(text, persona=persona, speak=speak, wait=False)
            request_id=result.get("request_id") if isinstance(result,dict) else None
            accepted = not (isinstance(result, dict) and
                            (result.get("error") or result.get("ok") is False))
        except (EngineOffline, OSError, ValueError) as exc:
            request_id=getattr(exc,"request_id",None)
            accepted = False
        call_ui(self.app, self._finish_send, text, accepted, speak, request_id)

    def _finish_send(self, text, accepted, speak, request_id=None):
        if not self.is_mounted:
            return
        self.pending = False
        self.last_request_id=request_id
        if accepted:
            self.app.flash("✓  Message sent")
            if self.id == "chat-bar" and speak and (STORE.get("stats") or {}).get("voice_loop_enabled") is False:
                self.screen.query_one("#page-chat")._sys("Voice loop is off", "△")
        else:
            # A timeout is ambiguous. Preserve the message and never auto-retry.
            if not self.field.value:
                self.field.value = text
                self.field.cursor_position = len(text)
                note = "Send unconfirmed · draft restored"
            else:
                self.failed = text
                note = "Send unconfirmed · Ctrl+R in an empty field restores it"
            if request_id:
                note+=" · check: starlight chat --result "+request_id
            self.app.flash("×  " + note)
            if self.id == "chat-bar":
                self.screen.query_one("#page-chat")._sys(note, "×")
        self._sync()
