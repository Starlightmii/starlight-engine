"""Shared message controls for the dashboard and conversation."""
from __future__ import annotations

from textual import work
from textual.containers import Horizontal
from textual.widgets import Input, Static

from .engine import EngineOffline
from .kitwidgets import call_ui
from .persona import PERSONA
from .store import STORE


def resolve_send(accepted: bool, resolved) -> "tuple[bool, str]":
    """Reconcile one ambiguous POST against the durable receipt ledger.

    A receipt proves acceptance even when the HTTP response was lost:
    `finished`/`finished_metadata` mean the engine already answered it and
    `running` means it is still in flight. Anything else stays unaccepted so
    the draft is preserved rather than silently discarded.
    """
    state = ""
    if not accepted and isinstance(resolved, dict):
        state = str(resolved.get("request_state") or "")
        if state in ("finished", "finished_metadata", "running"):
            accepted = True
    return accepted, state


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

    def _waiting(self):
        words = self.field.value.split(maxsplit=1)
        return self.pending and (not words or words[0].lower() not in ("/power", "/lock", "/unlock"))

    def _sync(self):
        ready = bool(self.field.value.strip())
        waiting = self._waiting()
        self.submit.set_class(ready and not waiting, "ready")
        self.submit.set_class(waiting, "sending")
        self.submit.update("◌  Sending" if waiting else "↵  Send" if ready else "/  Type")

    def take_submission(self, event):
        """Local controls have their own transport. Preserve pending chat drafts."""
        from .power import launch
        text = event.value.strip()
        if not text:
            event.input.focus()
            return None
        if launch(self.app, text):
            event.input.value = ""
            return None
        if self.pending:
            self.app.flash("Sending the previous message · draft kept")
            return None
        event.input.value = ""
        return text

    def on_input_changed(self, event):
        if hasattr(self, "field"):
            self._sync()

    def action_leave_input(self):
        self.screen.query_one("#page-dash" if self.id == "speak-bar" else "#page-chat").focus()

    def on_click(self, event):
        if event.button != 1 or event.widget is self.field:
            return
        event.stop()
        if event.widget is self.submit and self.field.value.strip() and not self._waiting():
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
        resolved=None
        try:
            result = engine.chat(text, persona=persona, speak=speak, wait=False)
            request_id=result.get("request_id") if isinstance(result,dict) else None
            accepted = not (isinstance(result, dict) and
                            (result.get("error") or result.get("ok") is False))
        except (EngineOffline, OSError, ValueError) as exc:
            request_id=getattr(exc,"request_id",None)
            accepted = False
            if request_id:
                # A lost POST is ambiguous, never auto-resent. Ask the
                # durable receipt ledger whether this exact ID was accepted.
                try:
                    resolved = engine.chat_result(request_id)
                except (EngineOffline, OSError, ValueError):
                    resolved = None
        call_ui(self.app, self._finish_send, text, accepted, speak, request_id, resolved)

    def _finish_send(self, text, accepted, speak, request_id=None, resolved=None):
        if not self.is_mounted:
            return
        self.pending = False
        self.last_request_id=request_id
        accepted, state = resolve_send(accepted, resolved)
        if accepted:
            if state in ("finished", "finished_metadata"):
                self.app.flash("✓  Message sent · confirmed by engine")
            elif state == "running":
                self.app.flash("✓  Message received · still working")
            else:
                self.app.flash("✓  Message sent")
            if self.id == "chat-bar" and speak and (STORE.get("stats") or {}).get("voice_loop_enabled") is False:
                self.screen.query_one("#page-chat")._sys("Voice loop is off", "△")
        else:
            # Unknown means the engine never accepted this ID. Preserve the
            # message and never auto-retry; a lost response is not a reason to
            # restore the draft when the receipt proves acceptance.
            if not self.field.value:
                self.field.value = text
                self.field.cursor_position = len(text)
                note = "Send not accepted · draft restored"
            else:
                self.failed = text
                note = "Send not accepted · Ctrl+R in an empty field restores it"
            if state == "unavailable":
                note = "Send unconfirmed · receipt storage unavailable · Ctrl+R to restore"
                if self.field.value:
                    self.failed = text
            if request_id:
                note+=" · check: starlight chat --result "+request_id
            self.app.flash("×  " + note)
            if self.id == "chat-bar":
                self.screen.query_one("#page-chat")._sys(note, "×")
        self._sync()
