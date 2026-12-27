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

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from . import fuzzy, theme
from .kitwidgets import call_ui
from .pages.settings import actions

NAV = [("dash", "Dashboard"), ("chat", "Go chat"), ("workers", "Go workers"),
       ("miclab", "Go mic lab"), ("settings", "Go settings"),
       ("doctor", "Go doctor"), ("memory", "Go memory"), ("stt", "Live transcription")]
# surfaces that are not pages (pushed over the current one by a method on
# the app, not by action_page) — the kit's boot splash lives here, and the
# entry is the door on pages that bind the same letter themselves
SCREENS = [("boot", "Boot checklist"), ("setup", "Setup wizard"),
           ("power", "Power modes and wake lock"),
           ("activity", "Agent activity console"), ("voice_view", "Toggle voice view"),
           ("theme", "Choose theme"), ("shader", "Change orb"),
           ("motion", "Pause or resume motion"), ("help", "Keyboard shortcuts")]


class Palette(ModalScreen[None]):
    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, host) -> None:
        super().__init__()
        self._host = host
        self._results = []
        self._registry = []
        self._loading = True
        self._dispatched = False

    def compose(self) -> ComposeResult:
        with Vertical(id="pal-box") as box:
            box.border_title = "✦  Command palette"
            box.border_subtitle = "Esc close"
            yield Input(placeholder="Search pages, commands and settings", id="pal-filter")
            yield OptionList(id="pal-list")
            yield Static("↑ ↓  Move     ↵  Select     Esc  Close", id="pal-keys")

    def on_mount(self) -> None:
        self.query_one("#pal-filter", Input).focus()
        self._refill()
        self._load_actions()

    @work(thread=True)
    def _load_actions(self):
        try:
            entries = actions()
        except Exception:
            entries = []
        call_ui(self.app, self._loaded, entries)

    def _loaded(self, entries):
        if self._dispatched or not self.is_mounted:
            return
        self._registry = entries
        self._loading = False
        self._refill(preserve=True)

    def _items(self) -> list[tuple[str, str, str, str]]:
        """(label, section, key, nav) — nav set means 'switch page'."""
        items = [(lbl, "NAV", f"nav:{name}", name) for name, lbl in NAV]
        items += [(lbl, "SCREENS", f"screen:{name}", "")
                  for name, lbl in SCREENS]
        items.extend([
            ("Start desktop observation", "DESKTOP", "observe:on", ""),
            ("Stop desktop observation", "DESKTOP", "observe:off", ""),
        ])
        items += [(lbl, sec, key, "") for sec, lbl, _v, _k, key in self._registry
                  if key != "ui_theme"]  # The picker already owns this action.
        return items

    def _refill(self, preserve=False):
        q = self.query_one("#pal-filter", Input).value.strip()
        ol = self.query_one("#pal-list", OptionList)
        previous = ol.highlighted
        selected = (self._results[previous][2] if preserve and previous is not None
                    and previous < len(self._results) else None)
        items = self._items()
        order = fuzzy.rank(q, [item[0] for item in items])
        self._results = [items[i] for i in order[:12]]
        p = theme.shell_pal(self.app)
        ol.clear_options()
        options = []
        cursor = 0
        for i, (label, section, key, nav) in enumerate(self._results):
            if key == selected:
                cursor = i
            tag = f"F{1+self._host.PAGES.index(nav)}" if nav else section.upper()
            line = Text(no_wrap=True, overflow="ellipsis")
            line.append(f" {tag[:11]:<12}", style=p["cyan" if nav else "lav"])
            name = Text(label)
            for pos in fuzzy.match_positions(q, label) or []:
                name.stylize("bold underline", pos, pos+1)
            line.append_text(name)
            options.append(Option(line, id=str(order[i])))
        if options:
            ol.add_options(options)
            ol.highlighted = cursor
        else:
            note = "Loading settings…" if self._loading else "No matches. Try a shorter search."
            ol.add_option(Option(Text(note, style=p["muted"]), disabled=True))
        count = f"{len(self._results)} of {len(order)}" if len(order) > 12 else str(len(order))
        self.query_one("#pal-box").border_subtitle = ("Loading settings…" if self._loading
                                                        else f"{count} results")

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "pal-filter":
            self._refill()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "pal-filter":
            self._run()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected):
        event.stop()
        # A background settings refresh can reorder results between
        # mouse-down and delivery. Never run the replacement at that index.
        if event.option_id is not None:
            items = self._items()
            item = items[int(event.option_id)]
            if item in self._results:
                self._run(self._results.index(item))

    def _run(self, selected=None) -> None:
        if self._dispatched:
            return
        ol = self.query_one("#pal-list", OptionList)
        idx = ol.highlighted
        app = self.app
        if selected is not None:
            idx = selected
        if idx is not None and 0 <= idx < len(self._results):
            _lbl, _sec, key, nav = self._results[idx]
            self._dispatched = True
            app.pop_screen()
            if nav:
                app.action_page(nav)  # sync page switch, no run_action
                return
            if key.startswith("observe:"):
                from ..desktop.observer import set_enabled
                enabled = key == "observe:on"
                try:
                    set_enabled(enabled)
                    app.flash("Desktop observation enabled" if enabled else "Desktop observation off")
                except OSError as exc:
                    app.flash(f"Desktop observation: {exc.strerror}")
                return
            if key.startswith("screen:"):
                name = key.split(":", 1)[1]
                if name in dict(SCREENS):
                    action = "activity_console" if name == "activity" else name
                    app.call_after_refresh(getattr(app, f"action_{action}"))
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
        self.query_one("#pal-filter", Input).focus()

    def _move(self, delta: int) -> None:
        ol = self.query_one("#pal-list", OptionList)
        n = len(self._results)
        if n:
            ol.highlighted = ((ol.highlighted or 0) + delta) % n

    def on_key(self, event) -> None:
        # fuzzy layer §2.6: arrows move; printable stays in the Input.
        if self.query_one("#pal-list").has_focus:
            return
        if event.key == "down":
            self._move(1)
            event.prevent_default()
        elif event.key == "up":
            self._move(-1)
            event.prevent_default()

    def on_click(self, event):
        if event.button == 1 and event.widget is self:
            self.action_cancel()

    def action_cancel(self) -> None:
        if not self._dispatched:
            self._dispatched = True
            self.app.pop_screen()

    CSS = """
    /* the kit's modal card: a dimmed backdrop over a surface panel with
       a primary hairline border (kit panels.py HelpScreen / screens4) */
    Palette { align: center middle; background: $background 60%; }
    #pal-box {
        width: 92%; max-width: 82; height: auto; max-height: 96%; padding: 0 1;
        background: $surface;
        border: solid $primary 62%;
        border-title-color: $primary;
    }
    #pal-filter { border: none; height: 3; background: $panel; padding: 1 2; }
    #pal-keys { height: 1; margin-top: 1; color: $text-muted; text-align: center; width: 100%; }
    #pal-list > .option-list--option-highlighted { background: $primary 24%; color: $text; }
    #pal-list > .option-list--option-hover { background: $secondary 14%; }
    StarlightApp.tiny #pal-list { max-height: 7; }
    #pal-list { height: auto; max-height: 13; border-top: solid $panel-lighten-1; }
    """
