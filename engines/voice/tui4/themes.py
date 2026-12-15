"""Live theme previews with explicit Apply and Cancel controls."""
from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Grid, Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Static

from . import theme as _theme
from .cockpit_themes import LABELS as _LABEL, canonical, remember
from .kitwidgets import card


class ThemeSwatch(Widget):
    """A mini Starlight rendered in another theme's palette."""

    DEFAULT_CSS = """
    ThemeSwatch {
        border: round $panel-lighten-2;
        padding: 0 1;
        height: 100%;
    }
    ThemeSwatch:hover { border: round $secondary; }
    ThemeSwatch.selected { border: double $primary; }
    """

    def __init__(self, th, in_use: bool = False, **kw) -> None:
        super().__init__(**kw)
        self.th = th
        self.in_use = in_use

    def on_mount(self) -> None:
        self.styles.background = self.th.background or "#0a0a12"

    def render(self) -> Text:
        c = _theme.palette(self.th)
        width = max(1, self.content_size.width)
        label, note = _LABEL.get(self.th.name, (self.th.name, ""))
        t = Text(no_wrap=True, overflow="ellipsis")
        if c["signature"]:
            t.append(c["mark"] + "  ", style="bold " + c["cyan"])
        t.append(label, style=f"bold {c['text']}")
        if self.in_use:
            active = "  ● Current" if t.cell_len + 11 <= width else "  ●"
            t.append(active, style=c["mint"])
        if self.content_size.height >= 3:
            t.append("\n" + note, style=c["muted"])
        if self.content_size.height >= 5:
            t.append("\n")
        t.append("\n")
        # Show the same three inks as the analyzer in a continuous strip.
        for i in range(width):
            x = i / max(1, width-1)
            tone = (_theme.blend(c["lav"], c["cyan"], x*2) if x < .5 else
                    _theme.blend(c["pink"], c["lav"], 2*x-1))
            t.append("━", style=tone)
        if self.content_size.height >= 4:
            t.append("\n◉ ", style=c["cyan"])
            t.append("Listening", style=c["text"])
            t.append("   ✦ ", style=c["pink"])
            t.append("Reply", style=c["text"])
        return t


class ThemeScreen(ModalScreen):
    """Try a palette immediately. Only Apply or Enter commits it."""

    BINDINGS = [
        ("escape", "cancel", "Cancel"), ("enter", "apply", "Apply"),
        ("left", "move(-1)", ""), ("right", "move(1)", ""),
        ("up", "step_row(-1)", ""), ("down", "step_row(1)", ""),
    ]

    def __init__(self, current: str) -> None:
        super().__init__()
        self.names = [t.name for t in _theme.ALL_THEMES]
        self.orig = current = canonical(current)
        self.sel = self.names.index(current) if current in self.names else 0

    def compose(self) -> ComposeResult:
        with card("✦  Theme preview", "← → ↑ ↓   browse", id="theme-card"):
            with VerticalScroll(id="theme-scroll"):
                with Grid(id="theme-grid"):
                    for i, th in enumerate(_theme.ALL_THEMES):
                        yield ThemeSwatch(th, in_use=th.name == self.orig,
                                          classes="selected" if i == self.sel else "")
            with Horizontal(id="theme-actions"):
                yield Static("Esc  Cancel", id="theme-cancel")
                yield Static("Enter  Apply", id="theme-apply")

    def on_mount(self):
        self.query_one("#theme-scroll").can_focus = False
        self._layout_grid(self.app.size)
        self._reveal()

    def on_resize(self, event):
        if self.is_mounted:
            self._layout_grid(event.size)
            self._reveal()

    def _layout_grid(self, size):
        self.columns = 3 if size.width >= 92 else 2 if size.width >= 52 else 1
        grid = self.query_one("#theme-grid")
        grid.styles.grid_size_columns = self.columns
        grid.styles.grid_columns = " ".join(["1fr"] * self.columns)
        rows = (len(self.names) + self.columns - 1) // self.columns
        room = min(40, int(size.height * .92)) - 4
        height = max(4, min(7, room // rows))
        grid.styles.grid_rows = str(height)
        grid.styles.height = rows * height
        self.query_one("#theme-card").styles.max_height = min(40, rows*height + 4)

    def _reveal(self):
        current = self.query(ThemeSwatch)[self.sel]
        current.scroll_visible(animate=False)
        if not current.size.width:
            self.call_after_refresh(current.scroll_visible, animate=False)
        name = self.names[self.sel]
        label = _LABEL.get(name, (name, ""))[0]
        mark = _theme.MARKS.get(name, "✦")
        self.query_one("#theme-card").border_title = f"{mark}  {label}   ·   {self.sel+1}/{len(self.names)}"

    def on_click(self, event):
        if event.button != 1:
            return
        if isinstance(event.widget, ThemeSwatch):
            event.stop()
            self.action_move(self.names.index(event.widget.th.name) - self.sel)
        elif event.widget.id == "theme-apply":
            event.stop()
            self.action_apply()
        elif event.widget is self or event.widget.id == "theme-cancel":
            event.stop()
            self.action_cancel()

    def action_step_row(self, direction):
        # Keep the column when the last row has fewer items.
        group = range(self.sel % self.columns, len(self.names), self.columns)
        self.action_move(group[(group.index(self.sel)+direction) % len(group)] - self.sel)

    def action_move(self, d: int) -> None:
        if not d:
            return
        cards = self.query(ThemeSwatch)
        cards[self.sel].remove_class("selected")
        self.sel = (self.sel + d) % len(self.names)
        cards[self.sel].add_class("selected")
        self.app.theme = self.names[self.sel]
        self._reveal()

    def action_apply(self) -> None:
        name = self.names[self.sel]
        if not remember(name):
            self.app.flash("Could not save theme preference. Preview remains open; Cancel restores the previous theme.")
            return
        self.app.theme = name
        from .pages.settings import _ui_theme
        _ui_theme(name)
        self.app.pop_screen()
        label = _LABEL[name][0]
        self.app.flash(f"Theme applied · {label}")

    def action_cancel(self) -> None:
        self.app.theme = self.orig
        self.app.pop_screen()
