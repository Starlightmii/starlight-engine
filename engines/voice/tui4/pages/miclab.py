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
import math
import os
import re as _re
import threading as _t
import time as _time
from collections import deque
from typing import TYPE_CHECKING, cast

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widget import Widget
from textual.widgets import DataTable, Digits, Static

from ..kitwidgets import (KV, LabPrompt, LevelMeter, Scope, Stepper,
                          ThresholdBars, call_ui, card, pal)
from ..store import STORE
from ..power import input_block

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
    return v if math.isfinite(v) else d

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
        yield Stepper(["autotune", "record", "train", "verify"], current=1,
                      id="lab-stepper")
        from ..voice_diagnostics import VoiceTimingPanel
        timing = VoiceTimingPanel(id="mic-voice-diagnostics")
        timing.display = os.environ.get("TUI4_FROZEN") != "1"
        yield timing
        with Horizontal(id="lab-main"):
            with card("Record · moonlight", "", id="lab-left"):
                yield LabPrompt()
                yield Digits("", id="countdown")
                yield Scope([], key="pink", id="lab-scope")
                yield LevelMeter("input", 0.0, 0.0, on=0.5, off=0.2,
                                 id="lab-meter")
            with Vertical(id="lab-right"):
                with card("Recorded calibration takes", "", id="takes-card"):
                    yield DataTable(id="takes", cursor_type="row")
                with card("Wake models", "live", id="models-card"):
                    yield ThresholdBars()
                    yield KV([], key_width=8, id="models-kv")

    def on_show(self) -> None:
        if not self.display:
            return
        # the kit's frame shows the takes table, the wake models and the
        # record card at once — the paint must not wait for the 0.25 s tick
        self._refresh()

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
        self._autotune = ""                   # last settled autotune (F4 mic row)
        self._rms_ema: float | None = None    # smoothed meter (research)
        self._takes_key = None
        self._next_takes = 0.
        self._take_rows = []
        self.query_one("#takes", DataTable).add_columns(
            "", "take", "len", "gate", "word")
        self.set_interval(0.25, self._refresh)

    def _payload(self) -> dict:
        """Canned lab state (the frozen golden's posed frame).

        Empty = live: the engine, its .score.json files and the ALSA
        state are the truth. The payload exists so a frozen frame can
        pose a mid-record session (countdown, take counter, the take
        board, a shaped scope) instead of reading the machine — the
        F4 golden used to depend on whatever was in ~/.hermes, so one
        new take broke it.
        """
        return STORE.get("miclab") or {}

    def _notify(self, s: str) -> None:
        # engine messages ("set takes first: press 1..9") were dropped on the
        # floor — user pressed g, nothing visible happened, looked broken
        self._last_msg = (s, _time.monotonic())
        self._notify_refresh()

    def _notify_refresh(self) -> None:
        if _t.get_ident() == self._app_tid:
            self._refresh()
        else:
            call_ui(self.app, self._refresh)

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
            # notify kept wired (was lambda s: None — every message the
            # reloaded engine raised, e.g. "set takes first", was dropped)
            self.lab = _m.MicLab(notify=self._notify)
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
        # The shared store already owns polling. A stale level must not keep
        # animating as if it described the microphone right now.
        if STORE.get("core_up") is False or STORE.sample_age("stats") > 6:
            return {}
        return STORE.get("stats") or {}

    def _takes(self, word: str) -> list[dict]:
        """Latest scored takes for `word` — .score.json sidecars (P1)."""
        canned = self._payload().get("takes") or []
        if canned:
            # a posed frame carries the board it is posing
            cw = self._payload().get("word")
            if cw and cw != word:
                return []
            return [dict(t) for t in canned]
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
            if not isinstance(j, dict):
                continue
            key = "moonlight_best" if word == "moonlight" else "zero_two_best"
            # len(".score.json") == 11, not 12 — the old slice ate the last
            # character of every take name (moonlight_002 → moonlight_00).
            out.append({"name": f.removesuffix(".score.json"),
                        "dur": _f(j.get("duration_s")),
                        "gate": _f(j.get("gate_max")),
                        "score": _f(j.get(key)),
                        "ok": (_f(j.get("gate_max")) > _GOOD_GATE
                               and _f(j.get(key)) > _GOOD_WORD)})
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
        self._blocked = input_block(stats) if stats else ("Signal unavailable", "F6 · Check the voice service")
        cap = stats.get("capture") or {}
        rms = _f(cap.get("rms", 0.0))
        if self._blocked:
            self._env.clear()
            rms = 0.
        else:
            self._env.append(rms)
        # EMA for the readable meters (scope keeps the raw envelope): the
        # 4Hz scalar jitters ±, so the bar flickered between colors at
        # near-threshold levels — smoothed value steadies the reading
        self._rms_ema = (rms if self._rms_ema is None
                         else 0.65 * self._rms_ema + 0.35 * rms)
        direct = bool(stats.get("listen_all") or stats.get("wake_scoring") == "off")
        self.query_one("#lab-stepper").display = not direct or getattr(lab,"mode","menu") != "menu"
        self._render_step(lab)
        self._render_record(lab, stats, rms)
        self._render_takes(lab)
        self._render_models(lab, stats)
        timing = self.query_one("#mic-voice-diagnostics")
        timing.refresh_reading()

    def _render_step(self, lab) -> None:
        """The kit stepper: autotune → record → train → verify."""
        mode = getattr(lab, "mode", "menu")
        current = {"tuning": 0, "record": 1, "train": 2, "done": 3,
                   "verify": 3}.get(mode, 1)
        try:
            self.query_one("#lab-stepper", Stepper).current = current
        except Exception:
            pass

    def _render_record(self, lab, stats: dict, rms: float) -> None:
        """Left card: prompt, countdown, scope, input level."""
        payload = self._payload()
        state = payload.get("state") or {}
        word = str(state.get("word") or getattr(lab, "word", "moonlight")
                   or "moonlight")
        mode = str(state.get("mode") or getattr(lab, "mode", "menu"))
        title = {"tuning": "Autotune", "train": "Train",
                 "done": "Done", "verify": "Verify"}.get(
                     mode, f"Record · {word}")
        cd = _i(state.get("countdown", getattr(lab, "_countdown", 0) or 0),
                0, 99)
        done = _i(state.get("done", getattr(lab, "cycles_done", 0) or 0),
                  0, 99)
        target = _i(state.get("target", getattr(lab, "cycles_target", 0) or 0),
                    0, 99)
        direct = bool(stats.get("listen_all") or stats.get("wake_scoring") == "off")
        if direct and mode == "menu":
            title = "Microphone · live"
        subtitle = (f"take {done} of {target} · esc cancel" if target
                    else "live input · d diagnose" if direct else "esc cancel")
        blocked = self._blocked if mode == "menu" else None
        if blocked:
            title = "Microphone"
            subtitle = "D · Diagnose"
        try:
            card_el = self.query_one("#lab-left")
            card_el.border_title = title
            card_el.border_subtitle = subtitle
            digits = self.query_one("#countdown", Digits)
            digits.update(str(cd) if cd else "")
            digits.display = bool(cd)
            prompt = self.query_one(LabPrompt)
            prompt.word = word
            prompt.blocked = blocked
            prompt.direct_listen = bool(stats.get("listen_all") or stats.get("wake_scoring") == "off") and mode == "menu"
            prompt.refresh()
            scope = self.query_one("#lab-scope", Scope)
            scope.samples = list(payload.get("env") or self._env)
            scope.refresh()
            vad = stats.get("vad_gate") or stats.get("vad") or {}
            on = _f(vad.get("speech_on"), 0.5)
            off = _f(vad.get("speech_off"), 0.2)
            env = list(self._env)
            cap = stats.get("capture") or {}
            # ONE mic, ONE scale: the F1 dash's mic meter shows the
            # ABSOLUTE capture level (0.42 / hold 0.61) and the kit's
            # F4 shows the absolute input level (0.34 / 0.52). This
            # meter used to normalise by the peak (0.42/0.61 -> 0.69)
            # and pegged the peak tick at 100% — a different number for
            # the same microphone.
            peak = _f(cap.get("peak")) or (max(env) if env else 0.0)
            meter = self.query_one("#lab-meter", LevelMeter)
            if blocked:
                meter.set_level(0., 0., None, None, readout="Paused" if stats else "—")
            else:
                meter.set_level(min(rms, 1.0), min(peak, 1.0), on, off)
        except Exception:
            pass

    def _render_takes(self, lab) -> None:
        """Right card 1: the graded take board."""
        p = pal(self.app)
        try:
            table = self.query_one("#takes", DataTable)
            card_el = self.query_one("#takes-card")
        except Exception:
            return
        word = getattr(lab, "word", "moonlight")
        now = _time.monotonic()
        if word != getattr(self, "_takes_word", None) or now >= self._next_takes or self._payload():
            self._take_rows = self._takes(word)
            self._takes_word = word
            self._next_takes = now + 1.
        rows = self._take_rows
        short = 0 < table.size.width < 39
        # Preserve selection and scroll while only the hardware meter moves.
        key = (self.app.theme, short, rows)
        if self._takes_key == key and getattr(lab, "mode", "") != "tuning":
            return
        self._takes_key = key if getattr(lab, "mode", "") != "tuning" else None
        cursor = table.cursor_row
        table.clear()
        for t in rows:
            ok = t["ok"]
            name = t["name"].removeprefix(word + "_") if short else t["name"]
            table.add_row(
                Text("✓" if ok else "✕",
                     style=p["mint"] if ok else p["rose"]),
                Text(name, style=p["text"] if ok else p["rose"]),
                Text(f"{t['dur']:.1f}s", style=p["muted"]),
                Text(f"{t['gate']:.2f}",
                     style=p["text"] if t["gate"] > _GOOD_GATE else p["rose"]),
                Text(f"{t['score']:.2f}",
                     style=p["text"] if t["score"] > _GOOD_WORD else p["rose"]),
            )
        if rows:
            table.move_cursor(row=min(cursor, len(rows)-1))
        tl = self._train_lines() if getattr(lab, "mode", "") == "tuning" else []
        if getattr(lab, "mode", "") == "tuning" and tl:
            cur = None
            for ln in reversed(tl):
                m = _EPOCH_RE.search(ln)
                if m and m.group(1) == getattr(lab, "word", ""):
                    cur = m
                    break
            prog = (f"epoch {cur.group(2)}/{cur.group(3)} · loss {cur.group(4)}"
                    if cur else "preparing…")
            card_el.border_subtitle = prog
            return
        if rows:
            pass_n = sum(1 for t in rows if t["ok"])
            card_el.border_subtitle = f"{pass_n}/{len(rows)} pass · {word}" if short else (
                f"{pass_n}/{len(rows)} pass · targets gate "
                f">{_GOOD_GATE:.2f} word >{_GOOD_WORD:.2f}")
        else:
            card_el.border_subtitle = "no takes yet · R records"

    def _render_models(self, lab, stats: dict) -> None:
        """Right card 2: the wake models against their thresholds."""
        wake = stats.get("wake") or {}
        scores = wake.get("last_scores") or {}
        thresholds = wake.get("threshold") or {}
        rows = []
        for wd in ("moonlight", "zero_two"):
            rows.append((wd, _f(scores.get(wd)), _f(thresholds.get(wd))))
        direct = bool(stats.get("listen_all") or stats.get("wake_scoring") == "off")
        if direct:
            gate = (STORE.get("vad_debug") or {}).get("vad_gate") or {}
            rows = [("FireRed", _f(gate.get("prob")), _f(gate.get("speech_on"), 0.5))] if gate else []
        try:
            self.query_one("#models-card").border_title = "Speech detection" if direct else "Wake models"
            self.query_one("#models-card").border_subtitle = "direct listening · no wake word" if direct else "live"
            if self._blocked:
                self.query_one("#models-card").border_subtitle = self._blocked[0]
            self.query_one(ThresholdBars).set_rows([] if self._blocked else rows)
        except Exception:
            pass
        cap = stats.get("capture") or {}
        mic_info = STORE.get("mic") or {}
        dev = (cap.get("device_label") or cap.get("device")
               or mic_info.get("current") or "—")
        payload = self._payload()
        dataset = self._dataset_line(lab, payload)
        # the kit's mic row: the device + how the autotune left it. The
        # engine applies an ALSA capture %, not a dB gain, so this is
        # OUR fact in the kit's slot (the AEC mode lives in F5 settings).
        autotune = str(payload.get("autotune") or self._autotune_state(lab))
        try:
            cap_state = "running" if cap.get("running") else "not measured"
            gate = (STORE.get("vad_debug") or {}).get("vad_gate") or {}
            rows_kv = [("mic", f"{dev} · {cap_state}"),
                       ("capture", f"{cap.get('native_rate') or '—'} Hz · {cap.get('chunks_per_sec') or '—'} chunks/s"),
                       ("RMS", f"{_f(cap.get('rms')):.4f} · peak {_f(cap.get('peak')):.4f}"),
                       ("VAD", "speech" if gate.get("is_speech") else "silence" if gate else "unmeasured"),
                       ("frame", f"{_f(gate.get('mean_frame_ms')):.2f} ms" if gate else "—"),
                       ("dataset", dataset)]
            if self._blocked:
                # The input device can keep running behind a paused assistant.
                rows_kv = [("input", self._blocked[0]), ("device", f"{dev} · {cap_state}"),
                           ("dataset", dataset)]
            self.query_one("#models-kv", KV).set_rows(rows_kv if direct or self._blocked else
                                                      [("dataset",dataset),("mic",f"{dev} · {autotune}")])
        except Exception:
            pass

    def _dataset_line(self, lab, payload: dict | None = None) -> str:
        """The wake-models card's dataset row: the pool + its state.

        The kit's row is "<pool> wavs · ready". Ours adds the promotion
        queue when the pool is not fully ready ("112 wavs · 4 ready") —
        the pool itself is measured, never invented.
        """
        payload = self._payload() if payload is None else payload
        try:
            pool = _i(payload.get("pool", lab._pool_count()), 0, 99999)
            ready = _i(payload.get("ready", lab._ready_count()), 0, 99999)
        except Exception:
            pool = ready = 0
        if pool <= 0:
            return "no wavs yet"
        if ready >= pool:
            return f"{pool} wavs · ready"
        return f"{pool} wavs · {ready} ready"

    def _autotune_state(self, lab) -> str:
        """How the autotune left the mic — the F4 mic row's second field.

        The engine publishes the settled gain in its own `lines` ("final:
        boost 1 capture 30 (PA 15%)") and clears them on the next key, so
        the page remembers the last one it saw. Read-only: the ALSA
        state is read by the engine, never by the UI thread.
        """
        for ln in list(getattr(lab, "lines", ()) or ()):
            if ln.startswith("final: boost"):
                m = _re.search(r"capture (\d+)", ln)
                if m:
                    self._autotune = f"autotuned {m.group(1)}%"
                    return self._autotune
        return self._autotune or "not autotuned"
