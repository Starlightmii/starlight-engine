"""v2-parity extras for TUI v3: macros, recents, reasoning panel, mouse.

Self-contained additions that never require editing existing modules:

  MacroManager  — record / play / list slash-command macros
                  (~/.hermes/starlight/tui3_macros.json)
  Recents       — recently-used slash commands + favorites
                  (~/.hermes/starlight/tui3_recents.json)
  ThinkingPanel — framed REASONING renderer for the /thinking payload
  MouseHandler  — KEY_MOUSE → click / scroll_up / scroll_down callbacks

Import-only stdlib + .theme/.widgets, matching panels.py conventions.
All disk I/O is best-effort: a full/unwritable HOME must never kill the TUI.
"""
import curses
import json
import os
import re
import textwrap
import time

from . import theme as T
from . import widgets as W

__all__ = ["MacroManager", "Recents", "ThinkingPanel", "MouseHandler"]

# Raw tilde paths — expanded per-instance so tests can redirect HOME.
MACRO_FILE = "~/.hermes/starlight/tui3_macros.json"
RECENTS_FILE = "~/.hermes/starlight/tui3_recents.json"


# ── shared json helpers ──────────────────────────────────────────────────
def _load_json(path, default):
    """Load a JSON dict from `path`; return `default` on ANY failure."""
    try:
        with open(os.path.expanduser(path), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else default
    except Exception:
        return default


def _save_json(path, data):
    """Best-effort JSON dump; creates parent dirs; never raises."""
    try:
        full = os.path.expanduser(path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        return True
    except Exception:
        return False


# ═════════════════════════════════════════════════════════════════════════
# 1. MacroManager — record/play/list slash-command sequences
# ═════════════════════════════════════════════════════════════════════════
class MacroManager:
    """Record slash-command runs into named macros, replay them later.

    Storage: ~/.hermes/starlight/tui3_macros.json as
    {name: {"label": str, "created": ts, "cmds": ["/cmd", ...]}}.

    Integration in app.py::

        from .extras import MacroManager      # App.__init__
        self.macros = MacroManager()
        self.macros.start("morning")          # begin capturing
        self.macros.record("/layout debug")   # hook inside _submit()
        name = self.macros.stop()             # persist, returns "morning"
        for step in self.macros.play("morning"):
            self.commands.handle(step)
    """

    def __init__(self, path=MACRO_FILE):
        """Bind the storage path and load any previously saved macros.

        Integration::

            from .extras import MacroManager
            self.macros = MacroManager()                 # default location
            custom = MacroManager("/tmp/mymacros.json")  # override for tests
            assert isinstance(custom.list(), dict)
        """
        self.path = path
        self._store = _load_json(path, {})   # name -> {"label","created","cmds"}
        self._recording = None               # {"label","cmds"} while capturing

    # ── recording ────────────────────────────────────────────────────────
    def start(self, label):
        """Begin a new recording under `label` (discards an unfinished one).

        Integration::

            # commands.py — wire a /macro handler
            def cmd_macro(self, arg):
                if arg.startswith("rec "):
                    self.app.macros.start(arg[4:].strip())
                    self.app.notify("recording… run commands, then /macro stop", "info")
        """
        self._recording = {"label": (label or "macro").strip() or "macro", "cmds": []}
        return self._recording["label"]

    def record(self, cmd_str):
        """Append one slash-command string to the active recording.

        Integration::

            # app.py _submit() — capture every command while recording
            if self.commands.handle(text) and self.macros._recording:
                self.macros.record(text)      # no-op when not recording
            return
        """
        if self._recording is None:
            return False
        s = (cmd_str or "").strip()
        if s:
            self._recording["cmds"].append(s)
        return bool(s)

    def stop(self):
        """Finalize the recording; save it and return its name (None if empty).

        Integration::

            def cmd_macro(self, arg):
                if arg == "stop":
                    name = self.app.macros.stop()
                    self.app.notify(f"macro saved: /macro-run {name}" if name
                                    else "nothing recorded",
                                    "ok" if name else "warn")
        """
        if not self._recording:
            return None
        cmds = self._recording["cmds"]
        label = self._recording["label"]
        self._recording = None
        if not cmds:
            return None
        name = self._unique_name(self._slug(label))
        self._store[name] = {"label": label,
                             "created": time.time(),
                             "cmds": list(cmds)}
        _save_json(self.path, self._store)
        return name

    # ── accessors ────────────────────────────────────────────────────────
    def play(self, name):
        """Return the recorded command list for `name` ([] if unknown).

        Integration::

            # commands.py — replay entry point
            def cmd_macro_run(self, arg):
                for step in self.app.macros.play(arg.strip()):
                    self.commands.handle(step)     # each step is '/cmd …'
                self.app.notify(f"macro '{arg}' finished", "ok")
        """
        entry = self._store.get(name)
        return list(entry["cmds"]) if entry else []

    def list(self):
        """Return {name: ["/cmd", ...]} for palette/menu rendering.

        Integration::

            names = sorted(self.app.macros.list())
            self.overlay_text = ("MACROS",
                                 [f"  {n}  ({len(self.app.macros.list()[n])} steps)"
                                  for n in names] or ["— none yet —"])
        """
        return {name: list(entry.get("cmds", []))
                for name, entry in self._store.items()}

    @property
    def recording(self):
        """True while a capture is open (drives a ● REC badge in the topbar).

        Integration::

            if self.app.macros.recording:
                W.text(self.stdscr, 0, maxx // 2, "● REC",
                       self._a("crit", curses.A_BOLD))
        """
        return self._recording is not None

    # ── internals ────────────────────────────────────────────────────────
    @staticmethod
    def _slug(text):
        """Lowercase alnum+dashes slug for a macro label."""
        s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
        return s[:32] or "macro"

    def _unique_name(self, base):
        """Suffix -2/-3/… so a re-record never silently overwrites."""
        if base not in self._store:
            return base
        i = 2
        while f"{base}-{i}" in self._store:
            i += 1
        return f"{base}-{i}"


# ═════════════════════════════════════════════════════════════════════════
# 2. Recents — recently used commands + favorites
# ═════════════════════════════════════════════════════════════════════════
class Recents:
    """MRU list of slash commands with a favorites overlay, persisted.

    Most-recent-first (index 0 = newest); consecutive repeats collapse to
    one entry; caps at 64 recents / 32 favs. Storage:
    ~/.hermes/starlight/tui3_recents.json as {"recents": [...], "favs": [...]}.

    Integration in app.py::

        from .extras import Recents           # App.__init__
        self.recents = Recents()
        # _submit(), right before dispatch:
        self.recents.add(text)                # only when text.startswith("/")
    """

    MAX_RECENT = 64
    MAX_FAVS = 32

    def __init__(self, path=RECENTS_FILE):
        """Bind storage path and restore prior session state.

        Integration::

            from .extras import Recents
            self.recents = Recents()                    # default location
            assert self.recents.recent(5) == []         # fresh start
            assert isinstance(self.recents.favs(3), list)
        """
        self.path = path
        data = _load_json(path, {})
        self._recent = [str(s) for s in data.get("recents", [])][: self.MAX_RECENT]
        self._favs = [str(s) for s in data.get("favs", [])][: self.MAX_FAVS]

    def add(self, cmd_str):
        """Record one command as most-recent; consecutive repeats dedupe.

        Integration::

            # app.py _submit()
            if text.startswith("/"):
                self.recents.add(text)      # '/gpu /gpu' stores '/gpu' once
                self.commands.handle(text)
        """
        s = (cmd_str or "").strip()
        if not s:
            return
        if self._recent and self._recent[0] == s:   # consecutive repeat
            return
        if s in self._recent:
            self._recent.remove(s)                  # move-to-front
        self._recent.insert(0, s)
        del self._recent[self.MAX_RECENT:]
        self._persist()

    def toggle_fav(self, cmd_str):
        """Pin/unpin a command; returns True if now a favorite.

        Integration::

            # commands.py — '/fav /layout debug'
            def cmd_fav(self, arg):
                pinned = self.app.recents.toggle_fav(arg.strip() or "/help")
                self.app.notify(f"{'★ pinned' if pinned else 'unpinned'}: {arg}",
                                "ok" if pinned else "info")
        """
        s = (cmd_str or "").strip()
        if not s:
            return False
        if s in self._favs:
            self._favs.remove(s)
            self._persist()
            return False
        self._favs.insert(0, s)
        del self._favs[self.MAX_FAVS:]
        self._persist()
        return True

    def recent(self, n=8):
        """Return up to `n` most recent commands, newest first.

        Integration::

            # palette prefill — Ctrl+P with empty query shows history first
            entries = [(c, "RECENT", c) for c in self.app.recents.recent(6)]
            entries += self.commands.palette_entries()
        """
        return list(self._recent[: max(0, n)])

    def favs(self, n=8):
        """Return up to `n` favorite commands, oldest pin first.

        Integration::

            # input hint row above the prompt
            hint = "  ".join(self.app.recents.favs(3))
            if hint:
                W.text(self.stdscr, maxy - 3, 2, "★ " + hint, self._a("warn"))
        """
        return list(self._favs[: max(0, n)])

    def _persist(self):
        """Best-effort save of both lists (never raises)."""
        _save_json(self.path, {"recents": self._recent, "favs": self._favs})


# ═════════════════════════════════════════════════════════════════════════
# 3. ThinkingPanel — REASONING frame for the /thinking endpoint payload
# ═════════════════════════════════════════════════════════════════════════
class ThinkingPanel:
    """Static renderer for the /thinking payload {active,persona,text,last_text}.

    Draws a 'REASONING · PERSONA' frame; body is the live stream (active)
    or last_text (idle), word-wrapped and drawn A_DIM (+A_ITALIC when the
    terminal has it). While active, an animated ellipsis ticks in the
    footer. Pure draw — no state, safe to call every frame.

    Integration in app.py (debug layout, right column)::

        from .extras import ThinkingPanel
        # inside _draw_main(), where snap['thinking'] exists:
        ThinkingPanel.draw(self.stdscr, ty, tx, tw, th,
                           snap.get("thinking") or {}, self._a)
    """

    @staticmethod
    def draw(stdscr, y, x, w, h, thinking_dict, a):
        """Render the REASONING panel at (y, x, w, h).

        Integration::

            # app.py _draw_main(), debug layout right column
            th = max(4, upper_h // 3)
            ThinkingPanel.draw(self.stdscr, main_y, left_w,
                               maxx - left_w, th,
                               snap.get("thinking") or {}, self._a)
        """
        td = thinking_dict or {}
        active = bool(td.get("active"))
        persona = str(td.get("persona") or "")
        body = (td.get("text") or "").strip()
        if not body and not active:
            body = (td.get("last_text") or "").strip()

        title = "REASONING" + (f" · {persona.upper()}" if persona else "")
        frame_attr = a("thinking", curses.A_BOLD) if active else a("chrome")
        W.frame(stdscr, x, y, w, h, title, frame_attr, a("muted"))

        iy, ix, iw = y + 1, x + 2, max(8, w - 4)
        ih = max(1, h - 3)                      # reserve footer row
        if h < 4 or w < 12:
            return

        # body: dim (+italic when available), word-wrapped
        dim_extra = curses.A_DIM
        if hasattr(curses, "A_ITALIC"):
            dim_extra |= curses.A_ITALIC
        if body:
            rows = textwrap.wrap(body, width=iw)[:ih]
            for i, ln in enumerate(rows):
                W.text(stdscr, iy + i, ix, ln, a("text", dim_extra), maxw=iw)
        elif active:
            W.text(stdscr, iy, ix, "— warming up —", a("muted"))
        else:
            W.text(stdscr, iy, ix, "— quiet —", a("muted"))

        # footer: animated ellipsis while streaming
        fy = y + h - 2
        if active:
            dots = "." * (int(time.time() * 3.0) % 4)
            W.text(stdscr, fy, ix, f"{T.GLYPH['pulse']} thinking{dots}",
                   a("thinking", curses.A_BOLD), maxw=iw)
        elif body:
            W.text(stdscr, fy, ix, f"{T.GLYPH['dot']} last stream (idle)",
                   a("muted"), maxw=iw)


# ═════════════════════════════════════════════════════════════════════════
# 4. MouseHandler — KEY_MOUSE → callbacks
# ═════════════════════════════════════════════════════════════════════════
class MouseHandler:
    """Translate curses KEY_MOUSE events into click / scroll callbacks.

    Mask: BUTTON1_CLICKED (left click) | BUTTON4_PRESSED (wheel up) |
    BUTTON2_PRESSED (legacy terminals report wheel-down as BUTTON2).
    Every curses constant is hasattr-guarded; failures degrade to a no-op.

    Integration in app.py::

        from .extras import MouseHandler      # App.__init__
        self.mouse_h = MouseHandler(
            on_click=self.on_mouse_click,
            on_scroll_up=lambda: setattr(self.events, "scroll",
                                         self.events.scroll + 1),
            on_scroll_down=lambda: setattr(self.events, "scroll",
                                           max(0, self.events.scroll - 1)))
    """

    def __init__(self, on_click=None, on_scroll_up=None, on_scroll_down=None):
        """Store the three callbacks (any may be None to ignore that event).

        Integration::

            def _noop_click(y, x):
                pass                          # click coords arrive as (row, col)
            mh = MouseHandler(on_click=_noop_click)
            assert mh.on_click is _noop_click
            assert mh.enabled is False        # until .enable(stdscr)
        """
        self.on_click = on_click
        self.on_scroll_up = on_scroll_up
        self.on_scroll_down = on_scroll_down
        self.enabled = False

    def enable(self, stdscr):
        """Request mouse event reporting; call once from App.run() setup.

        Integration::

            def run(self):
                self.stdscr.nodelay(True)
                self.stdscr.keypad(True)
                if self.mouse:
                    self.mouse_h.enable(self.stdscr)
                ...
        """
        mask = 0
        for const in ("BUTTON1_CLICKED", "BUTTON4_PRESSED", "BUTTON2_PRESSED"):
            mask |= getattr(curses, const, 0)
        try:
            if mask:
                curses.mousemask(mask)
            stdscr.keypad(True)
            self.enabled = True
        except curses.error:
            self.enabled = False
        return self.enabled

    def disable(self):
        """Turn mouse reporting back off (pairs with /mouse toggle-off).

        Integration::

            # commands.py cmd_mouse()
            if not self.app.mouse:
                self.app.mouse_h.disable()
            else:
                self.app.mouse_h.enable(self.app.stdscr)
        """
        try:
            curses.mousemask(0)
        except Exception:
            pass
        self.enabled = False

    def handle(self, ch):
        """Feed getch() codes; returns ('click',y,x)/('scroll_*',y,x) or None.

        Integration::

            # app.py _handle_input(), right after reading ch
            if ch == curses.KEY_MOUSE:
                self.mouse_h.handle(ch)      # dispatches callbacks
                return
        """
        key_mouse = getattr(curses, "KEY_MOUSE", None)
        if ch != key_mouse:
            return None
        try:
            _mid, mx, my, _mz, bstate = curses.getmouse()
        except Exception:
            return None
        if hasattr(curses, "BUTTON1_CLICKED") and bstate & curses.BUTTON1_CLICKED:
            self.click(my, mx)
            return ("click", my, mx)
        if hasattr(curses, "BUTTON4_PRESSED") and bstate & curses.BUTTON4_PRESSED:
            self.scroll_up()
            return ("scroll_up", my, mx)
        if hasattr(curses, "BUTTON2_PRESSED") and bstate & curses.BUTTON2_PRESSED:
            self.scroll_down()
            return ("scroll_down", my, mx)
        return None

    def click(self, y, x):
        """Dispatch a left-click at cell (row, col); returns (y, x).

        Integration::

            # focus whatever panel was clicked
            def on_mouse_click(self, y, x):
                for key, (py, px, pw, ph) in self.panel_rects.items():
                    if py <= y < py + ph and px <= x < px + pw:
                        self.set_focus(key)
                return (y, x)
        """
        if self.on_click:
            try:
                self.on_click(y, x)
            except Exception:
                pass
        return (y, x)

    def scroll_up(self):
        """Fire the scroll-up callback (wheel away from user).

        Integration::

            mh = MouseHandler(on_scroll_up=self.events.scroll_up)  # if defined
            mh.scroll_up()                     # manual test: fires once
            assert mh.on_scroll_up is self.events.scroll_up
        """
        if self.on_scroll_up:
            try:
                self.on_scroll_up()
            except Exception:
                pass

    def scroll_down(self):
        """Fire the scroll-down callback (wheel toward user).

        Integration::

            mh = MouseHandler(on_scroll_down=lambda: self.app.notify("down", "info"))
            mh.scroll_down()                   # fires the lambda once
            mh.disable()                       # stops future reporting
        """
        if self.on_scroll_down:
            try:
                self.on_scroll_down()
            except Exception:
                pass
