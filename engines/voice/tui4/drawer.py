"""The notification drawer (kit round 4 · screens4.py DrawerScreen).

Every toast the app raises lands here, grouped by day, with unread dots —
so a message that scrolled past is still findable. The kit's drawer is a
right-side panel; ours is a modal card with the same content model.

The history lives in the app (the toasts are a UI fact, not engine data).
"""
from __future__ import annotations

import contextlib
import time
from typing import NamedTuple

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget

from .kitwidgets import card, key_hint, pal


class Notice(NamedTuple):
    kind: str          # ok | info | warn | error
    at: float          # epoch seconds
    title: str
    body: str
    read: bool = False


def _blend(fg: str, bg: str, amount: float) -> str:
    """Mix `amount` of fg into bg (the kit's theme.blend)."""
    f, b = fg.lstrip("#"), bg.lstrip("#")
    out = []
    for i in (0, 2, 4):
        lo, hi = int(b[i:i + 2], 16), int(f[i:i + 2], 16)
        out.append(f"{round(lo + (hi - lo) * amount):02x}")
    return "#" + "".join(out)


def _day_label(at: float) -> str:
    """The kit's group labels: NOW / EARLIER TODAY / YESTERDAY."""
    now = time.time()
    if at >= now - 3600:
        return "NOW"
    if time.strftime("%Y-%m-%d", time.localtime(at)) == \
            time.strftime("%Y-%m-%d", time.localtime(now)):
        return "EARLIER TODAY"
    if time.strftime("%Y-%m-%d", time.localtime(at)) == \
            time.strftime("%Y-%m-%d", time.localtime(now - 86400)):
        return "YESTERDAY"
    return time.strftime("%a %d %b", time.localtime(at)).upper()


class NotifList(Widget):
    """The grouped history: day → notices, newest first."""

    DEFAULT_CSS = "NotifList { height: auto; }"
    G = {"ok": ("●", "mint"), "info": ("◆", "lav"),
         "warn": ("▲", "amber"), "error": ("✕", "rose")}

    def __init__(self, notices: list | None = None, **kw) -> None:
        super().__init__(**kw)
        self.notices = notices or []

    def set_notices(self, notices: list) -> None:
        self.notices = notices or []
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        w = max(30, self.size.width or 40)
        t = Text(no_wrap=True, overflow="ellipsis")
        if not self.notices:
            t.append("no notifications yet", style=p["faint"])
            return t
        unread = sum(1 for n in self.notices if not n.read)
        t.append("Notifications", style=f"bold {p['text']}")
        t.append(" " * max(1, w - 24 - len(str(unread)) - 7), style=p["text"])
        t.append(f"{unread} unread", style=f"bold {p['lav']}")
        t.append("\ntoasts land here after they fade\n\n", style=p["faint"])
        counts = [("all", len(self.notices))]
        for k in ("error", "warn", "ok", "info"):
            n = sum(1 for x in self.notices if x.kind == k)
            if n:
                counts.append((k, n))
        for i, (lab, n) in enumerate(counts):
            if i == 0:
                t.append(f" {lab} {n} ",
                         style=f"bold {p['lav']} on "
                         f"{_blend(p['lav'], p['surface'], .16)}")
            else:
                t.append(f" {lab} ", style=p["muted"])
                t.append(f"{n} ", style=p["faint"])
            t.append(" ")
        t.append("\n\n")
        day = None
        first = True
        for n in self.notices:
            stamp = _day_label(n.at)
            if stamp != day:
                day = stamp
                t.append(f"{stamp}\n", style=f"bold {p['muted']}")
            g, key = self.G.get(n.kind, ("○", "muted"))
            wash = (" on " + _blend(p["lav"], p["surface"], .12)) if first \
                else ""
            first = False
            t.append("● " if not n.read else "  ", style=p["lav"] + wash)
            t.append(f"{g} ", style=f"bold {p[key]}" + wash)
            t.append(n.title, style=(f"bold {p['text']}" if not n.read
                                     else p["muted"]) + wash)
            t.append(" " * max(1, w - t.cell_len - 9), style=wash)
            t.append(f"{time.strftime('%H:%M', time.localtime(n.at))} ",
                     style=p["faint"] + wash)
            t.append("\n")
            if n.body:
                t.append("    " + n.body[: w - 6] + "\n", style=p["faint"])
            t.append("\n")
        t.rstrip()
        return t


class DrawerBody(VerticalScroll):
    can_focus = True


class DrawerKeys(Widget):
    DEFAULT_CSS = "DrawerKeys { height: 1; }"

    def render(self) -> Text:
        p = pal(self.app)
        t = Text()
        # Only the keys that DO something: the list is a rendered Text
        # (no cursor, nothing to open) — promising "enter open" was a dead
        # key in the drawer. Up/down scroll the list now that it lives in
        # a scrollable body.
        for i, (k, d) in enumerate([("↑↓", "scroll"), ("c", "clear"),
                                    ("n", "close"), ("esc", "close")]):
            if i:
                t.append("   ")
            t.append_text(key_hint(k, d, p))
        return t


class DrawerScreen(ModalScreen):
    """`n` — the notification history."""

    BINDINGS = [("escape", "app.pop_screen", "close"),
                ("n", "app.pop_screen", "close"),
                ("c", "clear", "Clear")]

    def __init__(self, notices: list | None = None, on_clear=None, **kw) -> None:
        super().__init__(**kw)
        self._notices = list(notices or [])
        self._on_clear = on_clear

    def compose(self) -> ComposeResult:
        with card("Notifications", "↑↓ scroll · n · esc close",
                  id="drawer-card"):
            with DrawerBody(id="drawer-body"):
                yield NotifList(self._notices, id="drawer-list")
            yield DrawerKeys(id="drawer-keys")

    def on_mount(self) -> None:
        # Focus the scrolling pane so arrow/page keys reach it immediately.
        with contextlib.suppress(Exception):
            self.query_one("#drawer-body", DrawerBody).focus()

    def action_clear(self) -> None:
        self._notices = []
        with contextlib.suppress(Exception):
            self.query_one("#drawer-list", NotifList).set_notices([])
        with contextlib.suppress(Exception):
            self.query_one("#drawer-body", DrawerBody).scroll_home(animate=False)
        if callable(self._on_clear):
            with contextlib.suppress(Exception):
                self._on_clear()
