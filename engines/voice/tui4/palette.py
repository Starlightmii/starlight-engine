"""Command palette — Mono §11.5 fuzzy-finder archetype (modal layer).

Ctrl+P opens (app.action_command_palette override — Textual's built-in
palette binds the same key; the override wins deterministically). All
printable input goes to the filter; ↑↓ move, Enter runs, Esc cancels.

Entries come from two sources:
  NAV      — app pages (switches page directly via app.action_page)
  REGISTRY — pages/settings.actions() labels; dispatched via settings.run()
             in an app-level worker thread (blocking POSTs/systemctl),
             ack lands in the topbar speak chip (app.flash) like F5 does.
"""
from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList
from textual.widgets.option_list import Option

from . import fuzzy
from .theme import STATUS_GLYPH
from .pages.settings import actions

NAV = [("dash", "Go dash"), ("chat", "Go chat"), ("workers", "Go workers"),
       ("miclab", "Go mic lab"), ("settings", "Go settings"),
       ("doctor", "Go doctor"), ("memory", "Go memory")]


class Palette(ModalScreen[None]):
    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, host) -> None:
        super().__init__()
        self._host = host
        self._order: list[int] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="pal-box"):
            yield Input(placeholder="type a command…", id="pal-filter")
            yield OptionList(id="pal-list")

    def on_mount(self) -> None:
        self.query_one("#pal-filter", Input).focus()
        self._refill()

    def _items(self) -> list[tuple[str, str, str, str]]:
        """(label, section, key, nav) — nav set means 'switch page'."""
        items = [(lbl, "NAV", f"nav:{name}", name) for name, lbl in NAV]
        items += [(lbl, sec, key, "") for sec, lbl, _v, _k, key in actions()]
        return items

    def _refill(self) -> None:
        q = self.query_one("#pal-filter", Input).value
        items = self._items()
        labels = [lbl for lbl, _s, _k, _n in items]
        order = fuzzy.rank(q, labels)
        ol = self.query_one("#pal-list", OptionList)
        ol.clear_options()
        for i in order[:12]:
            lbl, sec, _key, _nav = items[i]
            ol.add_option(Option(f"[dim]{sec}[/dim] {lbl}"))
        if not order:
            ol.add_option(Option("[dim]no match[/dim]", disabled=True))
        elif ol.highlighted is None:
            ol.highlighted = 0  # §11.5: top hit pre-selected on open/filter
        self._order = order

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "pal-filter":
            self._refill()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "pal-filter":
            self._run()

    def _run(self) -> None:
        ol = self.query_one("#pal-list", OptionList)
        idx = ol.highlighted
        app = self.app
        if idx is not None and idx < len(self._order):
            _lbl, _sec, key, nav = self._items()[self._order[idx]]
            app.pop_screen()
            if nav:
                app.action_page(nav)  # sync page switch, no run_action
                return

            # ack lands in the topbar speak chip (app.flash); the run
            # itself is a blocking POST/systemctl in a worker thread
            def doit() -> None:
                from .pages import settings as S
                try:
                    ack = S.run(key, app=app)  # blocking — worker thread
                except Exception as exc:      # never wedge the chip on a
                    ack = f"✗ {type(exc).__name__}"  # crashed action
                app.call_from_thread(app.flash, ack[:60])

            app.run_worker(doit, thread=True, exclusive=True, group="pal")
            return
        app.pop_screen()

    def _move(self, delta: int) -> None:
        ol = self.query_one("#pal-list", OptionList)
        n = ol.option_count
        if n:
            ol.highlighted = ((ol.highlighted or 0) + delta) % n

    def on_key(self, event) -> None:
        # fuzzy layer §2.6: arrows move; printable stays in the Input.
        if event.key == "down":
            self._move(1)
            event.prevent_default()
        elif event.key == "up":
            self._move(-1)
            event.prevent_default()

    def action_cancel(self) -> None:
        self.app.pop_screen()

    CSS = """
    Palette { align: center middle; background: $surface 40%; }
    #pal-box { width: 72; height: auto; max-height: 16;
               border: round $accent; background: $surface; }
    #pal-filter { border: none; height: 3; }
    #pal-list { height: auto; max-height: 12; border-top: solid $border; }
    """
