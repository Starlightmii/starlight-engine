"""F4 Mic Lab — Textual front over the EXISTING moon/miclab.py engine.

Zero engine changes: we drive lab.key(code) and read lab attributes
(mode/sub/input_buf/lines/word/…), exactly like v1 does. Commands are
case-insensitive (Mono §2.2); path input stays exact.

F4 REBUILD (2026-09-28): the void center is now the instrument —
scope (rolling RMS envelope + VAD gate band + countdown), take board
(.score.json rows), train progress (last_retrain.log tail). The cryptic
keybar is gone; "?" opens the full key map. Engine has NO PCM endpoint
(/stats exposes scalar rms/peak @ ~12.5Hz chunks_per_sec) so the scope
is an ENVELOPE history, not an oscilloscope — honest to the data.
"""
from __future__ import annotations

import importlib
import json as _json
import os
import re as _re
import threading as _t
import time as _time
from collections import deque
from typing import TYPE_CHECKING, cast

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widget import Widget
from textual.widgets import Static

from ..persona import PERSONAS
from ..theme import DIM, HEALTHY, STATUS_GLYPH, WAITING, bar
from ..engine import ENGINE, safe

if TYPE_CHECKING:
    from ..app import StarlightApp

_MICLAB_DIR = os.path.expanduser(
    "~/.hermes/moonlight-voice/data/wakewords/miclab")
_RETRAIN_LOG = os.path.join(_MICLAB_DIR, "last_retrain.log")
_EPOCH_RE = _re.compile(r"\[(\w+)\]\s+ep\s+(\d+)/(\d+)\s+loss\s+([\d.]+)")
_GOOD_GATE = 0.52   # mirrors miclab.GOOD_GATE (engine constant, read-only)
_GOOD_WORD = 0.50

def _f(x, d: float = 0.0) -> float:
    """JSON scalar → finite float; engine data crosses HTTP, so a stray
    str/None/NaN must not kill the render loop."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return d
    return v if v == v else d  # NaN → default (v == v is False for NaN)

def _i(x, lo: int, hi: int) -> int:
    """Clamped int for index math (scope columns/glyphs)."""
    try:
        return max(lo, min(hi, int(x)))
    except (TypeError, ValueError, OverflowError):
        return lo

# one canonical table — footer, ? overlay and menu all derive from it (P3)
_KEYMAP = [
    ("R", "record — countdown, you speak, she grades every take"),
    ("I", "train/import — give her recordings, then practice on them"),
    ("D", "diagnose — mic, speech-gate and both word models"),
    ("T", "autotune — fixes mic loudness automatically"),
    ("G", "GO — inside record: start cycles · inside train: retrain"),
    ("V", "verify wakes — replays latest takes through the live chain"),
    ("M", "meters — mic device info"),
    ("L", "log — run a full diagnose pass"),
    ("W", "word — pick the word to teach (moonlight / zero_two)"),
    ("S", "take length — seconds per take"),
    ("E", "epochs — cycle 60/120/240/300"),
    ("P", "promote scored takes into the training pool"),
    ("1-9", "how many takes (record) · path digits (import)"),
    ("X", "abort a running op · at root: hot-reload the engine"),
    ("?", "this key map"),
    ("Esc", "back one level · at root: dashboard"),
]


class KeyMapScreen(Widget):
    """Modal key map (? overlay, P3). n/esc/? closes."""

    DEFAULT_CSS = """
    KeyMapScreen {
        width: 72; height: auto; max-height: 100%;
        background: $surface; border: round $accent; padding: 1 2;
    }
    """

    def compose(self) -> ComposeResult:
        rows = "\n".join(f"[b]{k:<4}[/b] {desc}" for k, desc in _KEYMAP)
        yield Static(f"[b]MIC LAB KEYS[/b]\n{rows}\n[dim]?/esc close[/dim]")

    def on_key(self, ev) -> None:
        if ev.key in ("escape", "question_mark", "n"):
            self.remove()
            ev.stop()


class MicLabPage(Widget):
    can_focus = True
    """Mic Lab: scope hero (center) + menu/takes (left) + instruments (rail)."""

    BINDINGS = [
        ("escape", "lab_esc", "Back"),
        ("x", "lab_x", "Abort/back"),
        ("enter", "lab_enter", "Submit"),
        ("question_mark", "keymap", "Keys"),
        ("r", "lab_key('r')", "Record"),
        ("d", "lab_key('d')", "Diagnose"),
        ("t", "lab_key('t')", "Autotune"),
        ("i", "lab_key('i')", "Train"),
        ("g", "lab_key('g')", "GO"),
        ("v", "lab_key('v')", "Verify"),
        ("m", "lab_key('m')", "Meters"),
        ("l", "lab_key('l')", "Log"),
        ("e", "lab_key('e')", "Epochs"),
        ("w", "lab_key('w')", "Word"),
        ("s", "lab_key('s')", "Take length"),
        ("p", "lab_key('p')", "Promote"),
        # path-input characters (digits/punct otherwise bubble to app
        # bindings = page-switch mid-typing). Page bindings shadow app ones.
        *[(d, "lab_key('" + d + "')", "") for d in "0123456789"],
        *[(c, "lab_key('" + c + "')", "")
          for c in ("dot", "underscore", "minus", "slash")],
    ]

    def compose(self) -> ComposeResult:
        with Horizontal(id="mlab-body"):
            with Vertical(id="mlab-left"):
                with VerticalScroll(id="mlab-menu-scroll"):
                    yield Static("", id="mlab-main")
                yield Static("", id="mlab-takes")
            with Vertical(id="mlab-center"):
                yield Static("", id="mlab-scope")
            with Vertical(id="mlab-rail-wrap"):
                yield Static("", id="mlab-instruments")
        yield Static("", id="mlab-hints")

    def on_show(self) -> None:
        # boot/page-switch race can leave focus on the hidden dash speak-input
        # (settings' proven fix — same claim here so r/t/d/i reach the engine)
        self.focus()

    def on_mount(self) -> None:
        from engines.voice.moon.miclab import MicLab  # engine, untouched
        # notify fires from BOTH: the engine's worker threads (train/diagnose)
        # AND, for instant messages ("set takes first"), the UI thread inside
        # key(). call_from_thread raises if already on the app thread, so
        # route by thread id (refresh is sync and cheap).
        self._app_tid = _t.get_ident()
        self.lab = MicLab(notify=self._notify)
        self._env = deque(maxlen=64)          # rolling RMS envelope (P0)
        self._last_stats_t = 0.0
        self._stats_cache: dict = {}
        self.set_interval(0.25, self._refresh)

    def _notify(self, s: str) -> None:
        # engine messages ("set takes first: press 1..9") were dropped on the
        # floor — user pressed g, nothing visible happened, looked broken
        self._last_msg = (s, _time.monotonic())
        self._notify_refresh()

    def _notify_refresh(self) -> None:
        if _t.get_ident() == self._app_tid:
            self._refresh()
        else:
            self.app.call_from_thread(self._refresh)

    # ── engine drive (same protocol as v1 _miclab_key) ───────────────
    @property
    def _at_root(self) -> bool:
        return (self.lab.sub is None and self.lab.input_buf is None
                and self.lab.mode == "menu")

    def action_lab_esc(self) -> None:
        if any(isinstance(c, KeyMapScreen) for c in self.children):
            self.query(KeyMapScreen).remove()
            return
        if self._at_root:
            cast("StarlightApp", self.app).action_page("dash")  # root → F1
        else:
            self.lab.key(27)               # input → menu → lab root
        self._refresh()

    def action_lab_enter(self) -> None:
        self.lab.key(13)                   # Enter submits path input
        self._refresh()

    def action_keymap(self) -> None:
        if not any(isinstance(c, KeyMapScreen) for c in self.children):
            self.mount(KeyMapScreen())

    def action_lab_x(self) -> None:
        if self.lab.sub is None and self.lab.input_buf is None:
            from engines.voice.moon import miclab as _m
            importlib.reload(_m)           # v1 parity: x = hot engine reload
            self.lab = _m.MicLab(notify=lambda s: None)
        else:
            self.lab.key(ord("x"))         # inside a section: abort/back
        self._refresh()

    _KEYCHAR = {"dot": ".", "underscore": "_", "minus": "-", "slash": "/"}

    def action_lab_key(self, ch: str) -> None:
        ch = self._KEYCHAR.get(ch, ch)
        if self.lab.input_buf is not None:
            for c in ch:
                self.lab.key(ord(c))       # path input: exact chars
        else:
            self.lab.key(ord(ch.lower()))  # commands case-insensitive
        self._refresh()

    # ── data readers (all read-only, engine untouched) ───────────────
    def _stats(self) -> dict:
        now = _time.monotonic()
        if now - self._last_stats_t > 0.2:      # 4Hz HTTP cap (was 0.25 render)
            self._stats_cache = safe(ENGINE.stats, None) or {}
            self._last_stats_t = now
        return self._stats_cache

    def _takes(self, word: str) -> list[dict]:
        """Latest scored takes for `word` — .score.json sidecars (P1)."""
        d = os.path.join(_MICLAB_DIR, word)
        if not os.path.isdir(d):
            return []
        out = []
        try:
            names = sorted((f for f in os.listdir(d)
                            if f.endswith(".score.json")), reverse=True)[:6]
        except OSError:
            return []
        for f in names:
            try:
                with open(os.path.join(d, f)) as sf:
                    j = _json.load(sf)
            except (OSError, ValueError):
                continue
            key = "moonlight_best" if word == "moonlight" else "zero_two_best"
            out.append({"name": f[:-12], "dur": j.get("duration_s", 0.0),
                        "gate": j.get("gate_max", 0.0),
                        "score": j.get(key, 0.0),
                        "ok": (j.get("gate_max", 0.0) > _GOOD_GATE
                               and j.get(key, 0.0) > _GOOD_WORD)})
        return out

    def _train_lines(self) -> list[str]:
        """Tail of last_retrain.log filtered to epoch/result lines (P2)."""
        try:
            with open(_RETRAIN_LOG, errors="replace") as fh:
                raw = fh.readlines()[-40:]
        except OSError:
            return []
        keep = [_re.sub(r"\s+", " ", ln).strip() for ln in raw
                if _EPOCH_RE.search(ln) or any(
                    k in ln for k in ("BEST", "PASS", "exported",
                                      "Traceback", "error"))]
        return keep[-6:]

    def _flash(self, msg: str) -> None:
        cast("StarlightApp", self.app).flash(msg)

    # ── render ──────────────────────────────────────────────────────
    def _refresh(self) -> None:
        if not hasattr(self, "lab"):
            return
        if not self.display:                      # off-screen: no work, no allocs
            return
        lab = self.lab
        stats = self._stats()
        cap = stats.get("capture") or {}
        rms = _f(cap.get("rms", 0.0))
        self._env.append(rms)
        accent = PERSONAS.get(lab.word, PERSONAS["moonlight"]).accent
        self._render_menu(accent)
        self._render_scope(stats, rms, accent)
        self._render_takes(lab, accent)
        self._render_instruments(stats, lab, accent)
        self._render_hints(lab)

    def _render_menu(self, accent: str) -> None:
        lab = self.lab
        if lab.mode == "menu" and not lab.lines:
            # engine gives empty lines at root; inject the teacher copy (kept)
            steps = [("T", "autotune", getattr(self, "_did_tune", False)),
                     ("R", "record takes", lab._ready_count() > 0
                      or lab._pool_count() > 0),
                     ("I→G", "train", bool(self._train_lines())),
                     ("V", "verify wake", False)]
            stepper = "  ".join(
                f"{STATUS_GLYPH['ok'] if done else STATUS_GLYPH['idle']} {k} {d}"
                for k, d, done in steps)
            lab.lines = [
                "teach her to wake when YOU say the word.",
                "",
                "[b]R[/b] RECORD — she counts down, you speak, she grades",
                "   every take ✓/✗ and re-asks the bad ones",
                "[b]I[/b] TRAIN — give her recordings (import files or",
                "   record new), then she practices (trains) on them",
                "[b]D[/b] DIAGNOSE — she's ignoring you? find out why:",
                "   checks mic, speech-gate and both word models",
                "[b]T[/b] AUTOTUNE — fixes mic loudness automatically",
                "",
                f"[dim]new here?  {stepper}[/dim]",
                "[dim]? all keys · esc back[/dim]",
            ]
            if lab.sub == "tune":
                self._did_tune = True
        title = {"record": "RECORD WIZARD", "tuning": "AUTOTUNE",
                 "diagnose": "DIAGNOSE", "done": "DONE"}.get(
                     lab.mode, f"MIC LAB · [{accent}]{lab.word}[/{accent}]")
        body = self.query_one("#mlab-main", Static)
        body.update("\n".join([f"[b]{title}[/b]"] + list(lab.lines)))

    def _render_scope(self, stats: dict, rms: float, accent: str) -> None:
        """Center hero: envelope scope + gate band + countdown (P0).

        ponytail: scalar-rms envelope, not a sample oscilloscope — the
        engine publishes no PCM endpoint. Upgrade when :8760 grows one.
        """
        env = list(self._env)
        mx = max(env) or 0.001
        # 2-row braille-ish envelope: mirrored half-block columns
        cols = 56
        step = max(1, len(env) // cols)
        pts = env[::step][-cols:]
        row_hi, row_lo = [], []
        for v in pts:
            h = min(1.0, v / max(mx, 0.05))
            row_hi.append("▁▂▃▅▆▇█▇"[_i(h * 7.99, 0, 7)] if h > 0.02 else " ")
            row_lo.append("▇▆▅▄▃▂▁ "[_i(h * 7.99, 0, 7)] if h > 0.02 else " ")
        vad = stats.get("vad_gate") or stats.get("vad") or {}
        speaking = bool(vad.get("is_speech", vad.get("is_speaking", False)))
        prob = _f(vad.get("prob", vad.get("confidence", 0.0)))
        gate_row = "".join("│" if i == _i(prob * 55, 0, 54) else " "
                           for i in range(55))
        cd = getattr(self.lab, "_countdown", 0)
        if cd:
            head = f"[b][{WAITING}]● REC — {cd}… speak![/{WAITING}][/b]"
        else:
            st, col = ("speech", HEALTHY) if speaking else ("silence", DIM)
            head = f"[{col}]{'●' if speaking else '○'} {st} · gate {prob:.2f}[/{col}]"
        scope = self.query_one("#mlab-scope", Static)
        scope.update(
            f"[b]SCOPE[/b]  rms {rms:.3f} · peak {mx:.3f}  ({len(pts)}×)\n"
            f"{head}\n"
            f"[{accent}]{''.join(row_hi)}[/{accent}]\n"
            f"[dim]{gate_row}▲[/dim]\n"
            f"[{accent}]{''.join(reversed(row_lo))}[/{accent}]")

    def _render_takes(self, lab, accent: str) -> None:
        """Take board: visible graded rows (P1) or train progress (P2)."""
        w = self.query_one("#mlab-takes", Static)
        tl = self._train_lines()
        if lab.mode == "tuning" and tl:
            cur = None
            for ln in reversed(tl):
                m = _EPOCH_RE.search(ln)
                if m and m.group(1) == lab.word:
                    cur = m
                    break
            prog = (f"epoch {cur.group(2)}/{cur.group(3)} · loss {cur.group(4)}"
                    if cur else "preparing…")
            w.update("\n".join(["[b]TRAIN PROGRESS[/b]", prog] + tl))
            return
        rows = self._takes(lab.word)
        if not rows:
            w.update("[dim]takes — none yet (R records, board fills here)[/dim]")
            return
        cyc = ""
        if lab.cycles_target:
            cyc = f" · cycle {lab.cycles_done}/{lab.cycles_target}" \
                  + (f" ({lab.cycles_bad} bad)" if lab.cycles_bad else "")
        lines = [f"[b]TAKES · {lab.word}[/b][dim]{cyc}[/dim]"]
        for t in rows:
            ok = t["ok"]
            g = (f"[{HEALTHY}]✓[/{HEALTHY}]" if ok
                 else f"[{WAITING}]↻ re-ask[/{WAITING}]")
            lines.append(
                f" {t['name'][-9:]:<9} {t['dur']:4.1f}s "
                f"gate {t['gate']:.2f} word {t['score']:.2f}  {g}")
        w.update("\n".join(lines))

    def _render_instruments(self, stats: dict, lab, accent: str) -> None:
        """Right rail grouped INPUT/GATE/MODELS/DATASET (P4)."""
        cap = stats.get("capture") or {}
        rms = _f(cap.get("rms"))
        env = list(self._env)
        hp = max(env) if env else 0.0
        col = (WAITING if rms > 0.05 else HEALTHY if rms > 0.015 else DIM)
        vad = stats.get("vad_gate") or stats.get("vad") or {}
        speaking = bool(vad.get("is_speech", vad.get("is_speaking", False)))
        wake = stats.get("wake") or {}
        scores = wake.get("last_scores") or {}
        thresholds = wake.get("threshold") or {}
        cb = stats.get("command_buffer") or {}
        model_rows = []
        for wd in ("moonlight", "zero_two"):
            sc = _f(scores.get(wd))
            th = _f(thresholds.get(wd))
            active = wd == lab.word
            c = accent if active else DIM
            mark = "◂" if active else " "
            model_rows.append(
                f"[{c}]{wd:<9} {sc:.2f}/{th:.2f} "
                f"{bar(min(sc / max(th, 0.01), 1.0), 10, c)} {mark}[/{c}]")
        pool = lab._pool_count()
        ready = lab._ready_count()
        rec = ("REC" if cb.get("recording") else
               "autotune" if lab.mode == "tuning" else "idle")
        inst = self.query_one("#mlab-instruments", Static)
        inst.update("\n".join([
            "[b]INPUT[/b]",
            f"rms  {bar(min(rms / 0.1, 1.0), 12, col)} {rms:.3f}",
            f"pk   {hp:.3f}  mic {cap.get('device_label', '?')} [{DIM}]{rec}[/{DIM}]",
            "[b]GATE[/b]",
            f"{'speech' if speaking else 'silence'}  prob "
            f"{_f(vad.get('prob', vad.get('confidence', 0.0))):.2f}",
            "[b]MODELS[/b]",
            *model_rows,
            "[b]DATASET[/b]",
            f"pool {pool} wavs · ready {ready} takes",
        ]))


    def _render_hints(self, lab) -> None:
        hints = self.query_one("#mlab-hints", Static)
        msg = getattr(self, "_last_msg", None)
        msg = msg[0] if msg and _time.monotonic() - msg[1] < 6 else None
        if lab.input_buf is not None:
            typed = lab.input_buf
            hints.update(f"path: {typed}▌  ·  [b]enter[/b] submit · "
                         f"[b]esc[/b] cancel")
        elif msg:
            hints.update(f"[b][{WAITING}]{msg}[/{WAITING}][/b]   "
                         f"[dim]? keys · esc back[/dim]")
        else:
            hints.update("[b]R[/b] record · [b]D[/b] diagnose · "
                         "[b]T[/b] autotune · [b]I[/b] train · "
                         "[b]?[/b] all keys · [b]esc[/b] dashboard")
