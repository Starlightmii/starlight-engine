"""The persona switcher (kit round 3 · screens.py PersonaScreen).

ctrl+alt+p (and Tab-Tab) used to flip the persona with no visible choice.
The kit's screen shows each persona as a tile: who is speaking, which
voice, what she answers to. Ours shows the same frame with OUR data:

  * the quote is her real last reply (conversations.jsonl),
  * the three bars are measured from her own words (persona_stats.py),
  * the voice line names the registry entry and whether it is resident,
  * the wake words come from the engine (`GET /stats.wake_words`).

Every chip in the keys row is bound. `space` synthesises a real sample
through :9880 (and restores the active persona's voice afterwards, since
the Lite server keeps exactly one voice resident); `e` edits the wake
words through `POST /config`; `n` opens the planned new-persona screen.
"""
from __future__ import annotations

import json
import os
import textwrap
import time
import urllib.error
import urllib.request

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Grid
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Input

from . import persona_stats, theme
from .kitwidgets import (call_ui, card, centre, _clip, keys_row, key_hint,
                         pal, spread, tbar)
from .persona import PERSONAS, PERSONA

_FROZEN = os.environ.get("TUI4_FROZEN") == "1"
_TTS = "http://127.0.0.1:9880"
_ENGINE = "http://127.0.0.1:8760"

#: What the vision screen says today. The plan lives in
#: docs/PERSONA_VISION.md — this is the UI's honest summary of it.
VISION_DOC = "docs/PERSONA_VISION.md"


# ── small http helpers (workers only) ───────────────────────────────
def _get(url: str, timeout: float = 2.0):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310
            return json.loads(r.read() or b"{}")
    except Exception:
        return None


def _post(url: str, payload: dict, timeout: float = 8.0):
    """(ok, body). Never raises: offline is an answer, not a crash."""
    try:
        if url == _ENGINE + "/config":
            try:
                from ..runtime_control import post_config, ControlError
            except ImportError:
                from runtime_control import post_config, ControlError
            try:
                return True, post_config(payload, timeout=timeout, base_url=_ENGINE)
            except ControlError as error:
                return False, {**(error.response or {}), "error": str(error),
                               "uncertain": error.uncertain}
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return True, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read() or b"{}")
        except Exception:
            body = {"error": f"HTTP {e.code}"}
        return False, body
    except Exception as e:
        return False, {"error": f"{type(e).__name__}: {e}"}


def _registry() -> dict:
    """{persona: voice facts} from the persona registry (voices.yaml)."""
    if _FROZEN:
        return {
            "moonlight": {"voice_id": "qiqi", "engine_dir": "qiqi_tts",
                          "ref": "qiqi_tts/ref_audio/ref.wav",
                          "style": "calm, warm, poetic, gentle"},
            "zero_two": {"voice_id": "zero_two", "engine_dir": "mi_tts",
                         "ref": "zerotwo_tts/ref_audio/ref.wav",
                         "style": "playful, bold, teasing, affectionate "
                                  "(calls user 'darling')"},
        }
    out: dict = {}
    try:
        from engines.voice.persona import load_personas
        for key, info in (load_personas() or {}).items():
            gsv = info.get("gpt_sovits") or {}
            pocket = info.get("pocket") or {}
            out[key] = {
                "voice_id": str(info.get("voice_id") or ""),
                "engine_dir": str(gsv.get("engine_dir") or ""),
                "ref": str(pocket.get("ref_wav")
                           or pocket.get("builtin_voice") or ""),
                "style": str(info.get("style") or ""),
            }
    except Exception:
        pass
    return out


def _tts_health() -> dict:
    if _FROZEN:
        return {"voices_loaded": ["moonlight"], "last_synth_s": 0.42}
    # 4 s: the Lite server is single-threaded, so /health QUEUES behind a
    # synthesis (a 2.4 s /say is normal here). A 2 s timeout read as
    # "no voices loaded" and the tile claimed "idle" while she spoke.
    return _get(_TTS + "/health", timeout=4.0) or {}


# ── formatting ──────────────────────────────────────────────────────
def _fmt_turns(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def _fmt_age(ts, now: float | None = None) -> str:
    """'today 20:20' / 'yesterday 19:52' / '3 days ago' / '12 Sep 18:04'."""
    try:
        ts = float(ts or 0)
    except (TypeError, ValueError):
        ts = 0.0
    if not ts:
        return "never"
    now = time.time() if now is None else now
    delta = now - ts
    if delta < 60:
        return "just now"
    a, b = time.localtime(ts), time.localtime(now)
    hm = time.strftime("%H:%M", a)
    if (a.tm_year, a.tm_yday) == (b.tm_year, b.tm_yday):
        return f"today {hm}"
    y = time.localtime(now - 86400)
    if (a.tm_year, a.tm_yday) == (y.tm_year, y.tm_yday):
        return f"yesterday {hm}"
    days = int(delta // 86400)
    if days < 7:
        return f"{days} day{'s' if days != 1 else ''} ago"
    return time.strftime("%d %b %H:%M", a)


def _sample_text(quote: str, fallback: str) -> str:
    text = (quote or fallback or "").strip()
    if len(text) > 160:
        text = text[:157].rsplit(" ", 1)[0] + "…"
    return text


# ── tiles ───────────────────────────────────────────────────────────
class PersonaTile(Widget):
    """One persona: name, badge, real voice, her last words, measured bars."""

    DEFAULT_CSS = "PersonaTile { height: 1fr; }"

    def __init__(self, key: str = "", data: dict | None = None,
                 is_new: bool = False, **kw) -> None:
        super().__init__(**kw)
        self.key = key
        self.data = data or {}
        self.is_new = is_new

    def render(self) -> Text:
        p = pal(self.app)
        w, h = max(20, self.size.width), max(6, self.size.height)
        t = Text(no_wrap=True, overflow="ellipsis")
        if self.is_new:
            t.append("\n" * max(0, h // 2 - 3))
            t.append_text(centre(Text("+", style=f"bold {p['lav']}"), w))
            t.append("\n\n")
            t.append_text(centre(Text("new persona",
                                      style=f"bold {p['text']}"), w))
            t.append("\n")
            t.append_text(centre(Text("planned — quick or trained",
                                      style=p["faint"]), w))
            t.append("\n\n")
            t.append_text(centre(key_hint("n", "the plan", p), w))
            return t
        d = self.data
        on = bool(d.get("is_on"))
        accent = d.get("accent") or p["pink"]
        t.append(("♛ " if on else "○ ") + (d.get("label") or self.key.upper()),
                 style=f"bold {accent if on else p['muted']}")
        if on:
            t.append(" " * max(1, w - t.cell_len - 8))
            t.append(" active ", style=f"bold {p['bg']} on {accent}")
        t.append("\n")
        t.append(_clip(d.get("voice_line") or "", w) + "\n", style=p["muted"])
        t.append("\n")
        quote = d.get("quote") or ""
        if quote:
            for ln in textwrap.wrap(f"“{quote}”", w)[:3]:
                t.append(ln + "\n", style=f"italic {p['text']}")
        else:
            t.append(("reading her words…" if d.get("loading")
                      else "no turns logged yet") + "\n",
                     style=p["faint"])
        t.append("\n")
        if d.get("loading"):
            t.append("measuring…\n", style=p["faint"])
        elif d.get("has_data"):
            bar = accent if on else theme.blend(accent, p["surface"], .45)
            for name, frac in d.get("traits") or []:
                t.append(f"{name:<10}", style=p["muted"])
                t.append_text(tbar(frac, w - 15, bar, p["line"]))
                t.append(f" {frac:.2f}\n", style=p["text"])
        else:
            t.append("traits need her words\n", style=p["faint"])
        t.append("\n")
        # wrap, never clip: "631 turns · last used yesterday 19:52" is 37
        # cells and the tile is 36 — the time is the point.
        stats = textwrap.wrap(d.get("stats_line") or "", w)[:2]
        if stats:
            t.append("\n".join(stats), style=p["faint"])
        wake = d.get("wake_line") or ""
        if wake:
            # 3 lines: the registry's longest list (7 phrases) needs them,
            # and the tile has the rows — a clipped list looks complete.
            wl = textwrap.wrap("answers to " + wake, w)[:3]
            if stats:
                t.append("\n", style=p["faint"])
            t.append("\n".join(wl), style=p["faint"])
        return t


class PersonaKeys(Widget):
    """The kit's footer row — every chip is bound (see BINDINGS)."""

    DEFAULT_CSS = "PersonaKeys { height: 1; }"

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.status = ""
        self.tone = "mint"

    def set_status(self, msg: str, tone: str = "mint") -> None:
        self.status, self.tone = msg, tone
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        if self.status:
            left = Text(self.status, style=p[self.tone])
        else:
            left = Text("her traits are measured · switching loads her "
                        "voice ~1 s", style=p["faint"])
        right = keys_row(p, [("←→", "pick"), ("space", "hear sample"),
                             ("e", "edit"), ("enter", "switch")])
        return spread(left, right, max(40, self.size.width))


# ── the switcher ────────────────────────────────────────────────────
class PersonaScreen(ModalScreen):
    """The kit's persona switcher — pick, hear, edit, switch."""

    BINDINGS = [
        ("escape", "app.pop_screen", "close"),
        ("left", "move(-1)", ""),
        ("right", "move(1)", ""),
        ("up", "move(-1)", ""),
        ("down", "move(1)", ""),
        ("space", "sample", "hear sample"),
        ("e", "edit", "edit"),
        ("n", "new_persona", "new persona"),
        ("enter", "switch", "switch"),
    ]

    def __init__(self, voices: dict | None = None,
                 wakes: dict | None = None,
                 stats: dict | None = None,
                 registry: dict | None = None,
                 health: dict | None = None) -> None:
        super().__init__()
        self._voices = voices or {}
        self._wakes = dict(wakes or {})
        self._stats = stats or {}
        self._reg = registry or {}
        self._health = health or {}
        # the kit puts the CURRENT persona first; enter must never switch
        # away just because index 0 happened to be moonlight.
        self._keys = [k for k in PERSONAS]
        cur = PERSONA.current.key
        if cur in self._keys:
            self._keys.remove(cur)
            self._keys.insert(0, cur)
        self._sel = 0
        self._data: dict = {}
        self._tiles: dict[str, PersonaTile] = {}
        self._cards: list = []
        self._busy = False
        self._tok = 0
        self._loaded = False

    # ── compose ─────────────────────────────────────────────────────
    def compose(self) -> ComposeResult:
        with card("Switch persona", "ctrl+alt+p · esc close",
                  id="persona-card"):
            with Grid(id="persona-grid"):
                for key in self._keys:
                    data = self._tile_data(key)
                    self._data[key] = data
                    on = data["is_on"]
                    sub = ("current" if on
                           else "default" if key == "moonlight" else "idle")
                    c = card("", sub, classes="ptile" + (
                        " selected" if key == self._keys[self._sel]
                        else ""))
                    with c:
                        tile = PersonaTile(key, data)
                        self._tiles[key] = tile
                        yield tile
                    self._cards.append(c)
                with card("", "planned", classes="ptile"):
                    yield PersonaTile(is_new=True)
            yield PersonaKeys(id="persona-keys")

    def on_mount(self) -> None:
        if self._stats:
            self._apply(self._stats, self._health, self._reg)
        else:
            self._refresh()
        if not _FROZEN:
            self.set_interval(2.0, self._refresh)

    # ── live data ───────────────────────────────────────────────────
    def _tile_data(self, key: str) -> dict:
        info = PERSONAS.get(key)
        reg = self._reg.get(key) or {}
        entry = (self._stats.get("personas") or {}).get(key) or {}
        loaded = set(self._health.get("voices_loaded") or [])
        n = int(entry.get("turns") or 0)
        voice_bit = (reg.get("engine_dir") or reg.get("voice_id")
                     or self._voices.get(key) or "—")
        # claim residency only when /health actually answered
        resident = ("resident" if key in loaded else "idle"
                    if "voices_loaded" in self._health else "")
        voice_line = " · ".join(
            x for x in ("Starlight GGML", voice_bit, resident) if x)
        wake = [w for w in (self._wakes.get(key) or []) if w]
        return {
            "label": info.label if info else key.upper(),
            "accent": info.accent if info else None,
            "is_on": key == PERSONA.current.key,
            "voice_line": voice_line,
            "style": reg.get("style") or "",
            "quote": entry.get("last_reply") or "",
            "traits": persona_stats.traits(entry) if n else [],
            "has_data": bool(n),
            "loading": not self._loaded,
            "stats_line": (f"{_fmt_turns(n)} turns · last used "
                           f"{_fmt_age(entry.get('last_ts'))}"
                           if n else "no turns yet"),
            "wake_line": " · ".join(wake),
        }

    def _apply(self, stats: dict, health: dict, reg: dict) -> None:
        self._stats = stats
        # keep the last good residency: an empty response is "not measured
        # this second", not "no voice is loaded"
        if health:
            self._health = health
        self._loaded = True
        if reg:
            self._reg = reg
        for key, tile in self._tiles.items():
            data = self._tile_data(key)
            self._data[key] = data
            tile.data = data
            tile.refresh()

    @work(thread=True, exclusive=True, group="persona-stats")
    def _refresh(self) -> None:
        stats = persona_stats.snapshot()
        health = _tts_health()
        reg = _registry()
        call_ui(self.app, self._apply, stats, health, reg)

    # ── selection / actions ─────────────────────────────────────────
    def action_move(self, d: int) -> None:
        if not self._keys:
            return
        self._sel = (self._sel + d) % len(self._keys)
        for i, c in enumerate(self._cards):
            c.set_class(i == self._sel, "selected")

    def action_switch(self) -> None:
        if not self._keys:
            return
        key = self._keys[self._sel]
        self.app.pop_screen()
        if key != PERSONA.current.key:
            self.app.action_persona_to(key)

    def action_sample(self) -> None:
        if not self._keys:
            return
        if self._busy:
            return
        key = self._keys[self._sel]
        info = PERSONAS.get(key)
        fallback = info.caption if info else ""
        text = _sample_text(self._data.get(key, {}).get("quote"), fallback)
        if not text:
            self._status("nothing to sample yet — she has not spoken", "faint")
            return
        self._busy = True
        label = info.label if info else key
        self._status(f"loading {label}'s voice…")
        self._sample(key, text)

    @work(thread=True, exclusive=True, group="persona-sample")
    def _sample(self, key: str, text: str) -> None:
        def voice_of(k: str) -> str:
            return ((self._reg.get(k) or {}).get("voice_id")
                    or self._voices.get(k) or k)

        active = PERSONA.current.key
        label = (PERSONAS[key].label if key in PERSONAS else key)
        active_label = (PERSONAS[active].label if active in PERSONAS
                        else active)
        loaded = list((_tts_health().get("voices_loaded") or []))
        swapped = False
        if key != active and key not in loaded:
            _post(_TTS + "/voice/enable", {"voice": voice_of(key)},
                  timeout=30)
            swapped = True
        ok, body = _post(_TTS + "/say",
                         {"text": text, "voice": voice_of(key),
                          "play": True}, timeout=90)
        if ok:
            s = body.get("synth_time_s")
            msg = (f"speaking {label} · {s:.2f} s"
                   if isinstance(s, (int, float)) else f"speaking {label}")
            call_ui(self.app, self._status, msg)
        else:
            call_ui(self.app, self._status,
                    f"sample failed · {body.get('error') or 'tts offline'}",
                    "rose")
        # The Lite server keeps ONE voice resident: the sample evicted the
        # active persona's voice, so put it back before a real turn pays
        # the reload. Disclose the swap; never hide it.
        if swapped:
            call_ui(self.app, self._status,
                    f"restoring {active_label}'s voice…", "faint")
            _post(_TTS + "/voice/disable", {"voice": voice_of(key)},
                  timeout=30)
            _post(_TTS + "/voice/enable", {"voice": voice_of(active)},
                  timeout=30)
            if not _FROZEN:
                call_ui(self.app, self._refresh)
        call_ui(self.app, self._sampled)

    def _sampled(self) -> None:
        self._busy = False
        self._status("space again to hear her · enter switches", "faint",
                     clear_after=3.0)

    def _status(self, msg: str, tone: str = "mint",
                clear_after: float = 0.0) -> None:
        self._tok += 1
        tok = self._tok
        try:
            self.query_one(PersonaKeys).set_status(msg, tone)
        except Exception:
            return
        if clear_after and not _FROZEN:
            def done() -> None:
                if self._tok == tok:
                    try:
                        self.query_one(PersonaKeys).set_status("")
                    except Exception:
                        pass
            self.set_timer(clear_after, done)

    def action_edit(self) -> None:
        if not self._keys:
            return
        key = self._keys[self._sel]
        self.app.push_screen(PersonaEditScreen(
            key, data=self._data.get(key) or {},
            wakes=dict(self._wakes), on_saved=self._wakes_saved))

    def _wakes_saved(self, words: dict) -> None:
        self._wakes = dict(words or {})
        for key, tile in self._tiles.items():
            tile.data["wake_line"] = " · ".join(
                x for x in (self._wakes.get(key) or []) if x)
            tile.refresh()

    def action_new_persona(self) -> None:
        self.app.push_screen(NewPersonaScreen())


# ── edit: voice (read-only truth) + wake words (editable) ───────────
class NoteLine(Widget):
    DEFAULT_CSS = "NoteLine { height: 1; }"

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.msg = ""
        self.tone = "faint"

    def set(self, msg: str, tone: str = "faint") -> None:
        self.msg, self.tone = msg, tone
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        return Text(_clip(self.msg, max(10, self.size.width)),
                    style=p[self.tone])


class VoiceFacts(Widget):
    """The voice identity — fixed by the registry, so it is a fact row."""

    DEFAULT_CSS = "VoiceFacts { height: auto; }"

    def __init__(self, data: dict, **kw) -> None:
        super().__init__(**kw)
        self.data = data

    def render(self) -> Text:
        p = pal(self.app)
        w = max(20, self.size.width)
        t = Text(no_wrap=True, overflow="ellipsis")
        t.append("voice   ", style=p["faint"])
        t.append(_clip(self.data.get("voice_line") or "—", w - 8),
                 style=p["text"])
        t.append("\n")
        style = self.data.get("style") or "—"
        for ln in textwrap.wrap(style, max(10, w - 8))[:2]:
            t.append("        " + ln + "\n", style=p["muted"])
        t.append("        fixed per persona · switching loads the resident "
                 "voice\n", style=p["faint"])
        return t


class PersonaEditScreen(ModalScreen):
    """Edit what is hers to edit — her wake words (the voice is fixed)."""

    BINDINGS = [("escape", "app.pop_screen", "close")]

    def __init__(self, key: str, data: dict, wakes: dict,
                 on_saved=None) -> None:
        super().__init__()
        self._key = key
        self._data = data or {}
        self._wakes = dict(wakes or {})
        self._on_saved = on_saved
        self._saving = False

    def compose(self) -> ComposeResult:
        label = self._data.get("label") or self._key.upper()
        with card(f"Edit {label}", "voice + wake words · esc close",
                  id="pedit-card"):
            yield VoiceFacts(self._data, id="pedit-voice")
            yield NoteLine(id="pedit-label")
            yield Input(
                value=", ".join(self._wakes.get(self._key) or []),
                placeholder="zero two, hey zero two, darling",
                id="pedit-words")
            yield NoteLine(id="pedit-status")

    def on_mount(self) -> None:
        self.query_one("#pedit-label", NoteLine).set(
            "answers to — comma separated; the engine matches the "
            "transcript against these words", "faint")
        self.query_one("#pedit-status", NoteLine).set(
            "enter saves · no repo files are written", "faint")
        self.query_one("#pedit-words", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._save(event.value)

    def _save(self, raw: str) -> None:
        if self._saving:
            return
        seen: set[str] = set()
        words: list[str] = []
        for w in raw.replace(";", ",").split(","):
            w = w.strip()
            if w and w.lower() not in seen:
                seen.add(w.lower())
                words.append(w)
        if not words:
            self._status("her words can't be empty — she would never wake",
                         "rose")
            return
        payload = dict(self._wakes)
        payload[self._key] = words
        self._saving = True
        self._status("saving…", "faint")
        self._send(payload)

    @work(thread=True, exclusive=True, group="persona-edit")
    def _send(self, payload: dict) -> None:
        ok, body = _post(_ENGINE + "/config", {"wake_words": payload})
        call_ui(self.app, self._saved, ok, body, payload)

    def _saved(self, ok: bool, body: dict, payload: dict) -> None:
        self._saving = False
        if not ok:
            self._status(f"not saved · {body.get('error') or 'engine offline'}",
                         "rose")
            return
        changed = (body.get("changed") or {}).get("wake_words")
        actual = changed if isinstance(changed, dict) else payload
        if self._on_saved:
            self._on_saved(actual)
        label = self._data.get("label") or self._key.upper()
        words = ", ".join(actual.get(self._key) or [])
        self.app.pop_screen()
        self.app.toast("ok", "wake words saved", f"{label} answers to {words}")

    def _status(self, msg: str, tone: str) -> None:
        try:
            self.query_one("#pedit-status", NoteLine).set(msg, tone)
        except Exception:
            pass


# ── new persona: the foundation + the written vision ────────────────
class VisionBody(Widget):
    DEFAULT_CSS = "VisionBody { height: auto; }"

    def render(self) -> Text:
        p = pal(self.app)
        w = max(20, self.size.width)
        t = Text(no_wrap=True, overflow="ellipsis")
        t.append("two ways to give her a new voice\n\n", style=p["muted"])

        def path(name: str, first: str, second: str) -> None:
            t.append(f"  {name:<14}", style=f"bold {p['text']}")
            for ln in textwrap.wrap(first, max(20, w - 18))[:1]:
                t.append(ln + "\n", style=p["muted"])
            for ln in textwrap.wrap(second, max(20, w - 18))[:1]:
                t.append(" " * 16 + ln + "\n", style=p["faint"])
            t.append("\n")

        path("quick voice",
             "a reference clip on the base GPT-SoVITS Lite models",
             "the whole voice, in minutes")
        path("trained voice",
             "long recordings and an auto-tuned training run for this box",
             "closest to her, in hours")

        t.append("what exists today\n", style=f"bold {p['text']}")
        t.append("  the switcher, the registry shape (voice_source · ref_wav\n"
                 "  · model_dir) and the written plan. no voice is created\n"
                 "  yet — this screen is the foundation.\n\n",
                 style=p["faint"])
        t.append("the plan\n", style=f"bold {p['text']}")
        t.append("  " + VISION_DOC, style=p["lav"])
        return t


class NewPersonaScreen(ModalScreen):
    """Foundation only: the two planned paths, nothing fake to press."""

    BINDINGS = [("escape", "app.pop_screen", "close")]

    def compose(self) -> ComposeResult:
        with card("New persona", "planned · nothing is built yet",
                  id="pnew-card"):
            yield VisionBody(id="pnew-body")
            yield NoteLine(id="pnew-keys")

    def on_mount(self) -> None:
        self.query_one("#pnew-keys", NoteLine).set(
            f"esc close · the plan: {VISION_DOC}", "faint")
