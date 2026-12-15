"""First-run setup: welcome, microphone, direct listening, voice, local model, finish.

Discovery and configuration calls run on background workers; a failed apply
or marker write stays on the current step and can be retried. Completion is
per user in XDG_STATE_HOME (default ~/.local/state) and is atomic.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import platform
import time
import tempfile
from pathlib import Path
import urllib.request
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import Static

from ..kitwidgets import Stepper, Wordmark, card, key_hint, pal, call_ui


def _axis(width: int, labels: list[tuple[float, str]]) -> str:
    """Place labels at fractional positions 0..1 on a line of `width`."""
    row = [" "] * width
    for frac, lab in labels:
        start = int(frac * (width - len(lab)))
        for i, ch in enumerate(lab):
            if 0 <= start + i < width:
                row[start + i] = ch
    return "".join(row)


def _blend(fg: str, bg: str, amount: float) -> str:
    """Mix `amount` of fg into bg (the kit's theme.blend)."""
    f = fg.lstrip("#")
    b = bg.lstrip("#")
    out = []
    for i in (0, 2, 4):
        lo, hi = int(b[i:i + 2], 16), int(f[i:i + 2], 16)
        out.append(f"{round(lo + (hi - lo) * amount):02x}")
    return "#" + "".join(out)


def _dbfs(x: float) -> str:
    """A linear amplitude → dBFS (the kit's level card is in dB).

    Silence is "—", not "−∞": the kit's convention for a number it does
    not have, and a level of zero means "no signal", not minus infinity.
    """
    if x <= 0:
        return "—"
    return f"{20 * math.log10(x):.0f}"


STEPS = ["welcome", "microphone", "listening", "voice", "model", "done"]

VOICES_DIR = os.path.expanduser("~/.hermes/moonlight-voice")
MODELS_DIRS = ("/opt/starlight-venvs/models",
               os.path.expanduser("~/.hermes/models"))

# where the "first run already happened" marker lives. The TUI owns this
# directory (the doctor's report is next door), so no engine change and no
# root: delete the file and the wizard asks again.
def state_path() -> Path:
    root = os.environ.get("XDG_STATE_HOME")
    base = Path(root) if root and Path(root).is_absolute() else Path.home()/".local/state"
    return base/"starlight/tui/setup.json"

SETUP_STATE = str(state_path())
SETUP_SCHEMA = 1
_FROZEN = os.environ.get("TUI4_FROZEN") == "1"


def setup_done() -> dict:
    """A completed setup is per-user and survives upgrades or reinstall."""
    path = Path(SETUP_STATE)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data,dict) and data.get("completed") is True else {}
    except (OSError,ValueError):
        return {}


def mark_setup_done(**extra) -> bool:
    """Atomic, private marker. Never claim completion if persistence failed."""
    if _FROZEN:
        return True
    path = Path(SETUP_STATE)
    temp = None
    try:
        path.parent.mkdir(parents=True,exist_ok=True)
        data = {**extra,"schema":SETUP_SCHEMA,"completed":True,
                "at":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime())}
        with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,
                                         prefix=".setup-",delete=False) as fh:
            temp = Path(fh.name)
            json.dump(data,fh,indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp,path)
        return True
    except (OSError,ValueError,TypeError):
        return False
    finally:
        if temp is not None:
            with contextlib.suppress(OSError):
                temp.unlink(missing_ok=True)


class Choices(Widget):
    """A radio list: options with a name, a sub-line and a badge.

    The selection is the WIDGET's (`sel`), and the screen keeps its own
    copy: the wizard recomposes on every step change, so a selection
    held only here would be lost the moment the frame is rebuilt.
    """

    DEFAULT_CSS = "Choices { height: 1fr; }"
    WARN_BADGES = ("tight", "won't fit", "noisy")

    def __init__(self, options: list | None = None, sel: int = 0,
                 foot: str = "", on_select=None, **kw) -> None:
        super().__init__(**kw)
        self.options, self.sel, self.foot = options or [], sel, foot
        self.on_select = on_select

    def move(self, delta: int) -> None:
        """Move the radio (the wizard's ↑/↓)."""
        if not self.options:
            return
        self.sel = (self.sel + delta) % len(self.options)
        if self.on_select:
            self.on_select(self.sel)
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        w = max(20, self.size.width or 40)
        t = Text(no_wrap=True, overflow="ellipsis")
        for i, (name, sub, badge) in enumerate(self.options):
            on = i == self.sel
            bg = " on " + _blend(pal(self.app)["lav"],
                                pal(self.app)["surface"], .14)
            l1 = Text()
            l1.append("▍" if on else " ", style=p["lav"] + bg)
            l1.append(" ◉ " if on else " ○ ",
                      style=(p["lav"] if on else p["faint"]) + bg)
            l1.append(name, style=(f"bold {p['text']}" if on else p["text"]) + bg)
            bk = p["amber"] if badge in self.WARN_BADGES else p["mint"]
            right = Text(f"{badge} ", style=bk + bg) if badge else Text("")
            l1.append(" " * max(1, w - l1.cell_len - right.cell_len), style=bg)
            l1.append_text(right)
            l2 = Text()
            l2.append("▍" if on else " ", style=p["lav"] + bg)
            l2.append("   " + (sub[: w - 4] if sub else ""), style=p["muted"] + bg)
            t.append_text(l1)
            t.append("\n")
            t.append_text(l2)
            t.append("\n\n")
        if self.foot:
            t.append(self.foot, style=p["faint"])
        return t


class LevelCheck(Widget):
    """The kit's level-check card (screens.py:181) — the live mic check.

    "Read this aloud at your normal volume" + a dB-zoned level meter
    with the peak tick + what each number means + a verdict. The data
    is the engine's own: the capture level, the vad confidence and the
    wake score.
    """

    DEFAULT_CSS = "LevelCheck { height: 1fr; }"

    def __init__(self, line: str = "moonlight", level: float = 0.0,
                 peak: float = 0.0, checks: list | None = None,
                 verdict: str = "", db: bool = True, **kw) -> None:
        super().__init__(**kw)
        self.line = line
        self.level = level
        self.peak = peak
        self.checks = checks or []
        self.verdict = verdict
        self.db = db

    def render(self) -> Text:
        p = pal(self.app)
        w = max(30, self.size.width or 40)
        t = Text(no_wrap=True, overflow="ellipsis")
        t.append("Read this aloud at your normal volume:\n\n",
                  style=p["muted"])
        for ln in _wrap(f"“{self.line}”", w - 4):
            t.append("  " + ln + "\n", style=f"italic bold {p['text']}")
        t.append("\n")
        mw = w - 16
        t.append("level  ", style=p["muted"])
        pk = int(self.peak * mw)
        for i in range(mw):
            f = i / mw
            zone = (p["mint"] if f < 0.72 else p["amber"] if f < 0.9
                    else p["rose"])
            if i == pk:
                t.append("│", style=f"bold {p['text']}")
            elif f < self.level:
                t.append("█", style=zone)
            else:
                t.append("─", style=_blend(zone, p["surface"], 0.25))
        # the kit labels the meter in dB (−12 dB), not a percentage
        t.append(f"  {_dbfs(self.peak)} dB\n" if self.db
                 else f"  {self.level * 100:.0f}%\n", style=p["text"])
        t.append("       " + _axis(mw, [(0, "−60"), (0.33, "−40"),
                                      (0.66, "−20"), (0.9, "−6"),
                                      (1, "0")]) + "\n\n", style=p["faint"])
        G = {"ok": ("✓", "mint"), "warn": ("▲", "amber"),
             "bad": ("✕", "rose"), "next": ("○", "faint")}
        for label, val, note, st in self.checks:
            g, k = G[st]
            t.append(f"{g} ", style=f"bold {p[k]}")
            t.append(f"{label:<14}", style=p["text"] if st != "next"
                     else p["muted"])
            t.append(f"{val:<12}", style=p["text"] if st != "next"
                     else p["faint"])
            t.append(note + "\n", style=p["faint"])
        if self.verdict:
            t.append("\n● ", style=p["mint"])
            t.append(self.verdict, style=f"bold {p['mint']}")
        return t


def _wrap(text: str, width: int) -> list[str]:
    """textwrap without the import (the wizard keeps its deps small)."""
    import textwrap
    return textwrap.wrap(text, max(8, width)) or [text]


class SetupStep(Screen):
    """One wizard step: the wordmark, the stepper, the cards and the nav.

    The screen owns the SELECTION (`self.sel`) and the Choices widget is
    told about it: the frame is recomposed on every step change, so a
    selection held only inside the widget would be lost the moment the
    screen rebuilt.
    """

    BINDINGS = [
        ("escape", "step_back", "Back"),
        ("left", "step_back", "Back"),
        ("right", "step_fwd", "Next"),
        ("enter", "step_fwd", "Next"),
        ("up", "sel_up", "Up"),
        ("down", "sel_down", "Down"),
        ("k", "sel_up", "Up"),
        ("j", "sel_down", "Down"),
        ("r", "retry", "Refresh devices"),
    ]

    def __init__(self, step: int = 0, **kw) -> None:
        super().__init__(**kw)
        self.step = step
        # one selection PER STEP: the frame is rebuilt on every step
        # change, so a single index would be lost — and stepping back
        # to the microphone should still show the mic you picked.
        self._sels: dict[int, int] = {}
        self.applied: list[str] = []   # what this session actually wrote
        self._title = ""
        self._busy = False
        self._message = ""
        self._chosen_mic = None
        self._chosen_voice = None
        self._mic_cache = {}
        self._voice_cache = {}
        self._catalog_ready = False

    @property
    def sel(self) -> int:
        """The radio's index on THIS step."""
        return self._sels.get(self.step, 0)

    @sel.setter
    def sel(self, value: int) -> None:
        self._sels[self.step] = int(value)

    # ── data ──────────────────────────────────────────────────────
    def _input_rows(self):
        return [e for e in self._mic_cache.get("inputs",[]) if isinstance(e,dict)
                and isinstance(e.get("idx"),int)
                and not any(k in str(e.get("name","")).lower() for k in ("monitor of","/alsa playback"))]

    def _mic_options(self):
        cur=(self._mic_cache.get("current") or {}).get("idx")
        return [(str(e.get("name") or e["idx"]),
                 f"{e.get('kind','input')} · {int(e.get('rate') or 0)//1000} kHz · {e.get('channels','?')} ch",
                 "current" if e["idx"]==cur else "")
                for e in self._input_rows()] or [
                 ("No input detected","Waiting for the voice service; R retries discovery","")]

    def _mic_index(self):
        rows=self._input_rows()
        sel=self._sels.get(1,0)
        return rows[min(sel,len(rows)-1)]["idx"] if rows else None

    def _take_options(self) -> list[tuple[str, str, str]]:
        """The Mic Lab's scored takes (the kit's wake-word step).

        The Mic Lab page lives on the HOME screen, below this wizard, so
        it is reached through the screen stack — `app.query_one` only
        searches the ACTIVE screen under Textual 0.89.1 and raised
        NoMatches.
        """
        out: list[tuple[str, str, str]] = []
        try:
            from .miclab import MicLabPage
            home = self.app.screen_stack[0]
            page = home.query_one("#page-miclab", MicLabPage)
            for t in page._takes("moonlight")[:3]:
                out.append((t["name"], f"gate {t['gate']:.2f} · word {t['score']:.2f}",
                            "pass" if t["ok"] else "miss"))
        except Exception:
            pass
        if not out:
            out = [("no takes yet", "press R in the Mic Lab to record some", "")]
        return out

    def _word_lists(self) -> dict:
        """The wake words she answers to (engine truth)."""
        try:
            from ..store import STORE
            words = (STORE.get("stats") or {}).get("wake_words")
            if isinstance(words, dict) and words:
                return words
        except Exception:
            pass
        return {}

    def _wake_options(self):
        # Retain this private method name for existing plugin callers.
        return [("Direct conversation","FireRed detects speech; no wake word or speaker verification","local")]

    def _voice_rows(self):
        names=self._voice_cache.get("voices") or []
        return [v for v in names if v in ("moonlight","zero_two")]

    def _voice_options(self):
        personas=self._voice_cache.get("personas") or {}
        return [(str((personas.get(v) or {}).get("display") or v),
                 str((personas.get(v) or {}).get("style") or "trained local voice"),
                 "loaded" if v in (self._voice_cache.get("loaded") or []) else "")
                 for v in self._voice_rows()] or [
                    ("No voices detected","Waiting for GSV-Lite; R retries discovery","")]

    def _voice_id(self):
        rows=self._voice_rows()
        sel=self._sels.get(3,0)
        return rows[min(sel,len(rows)-1)] if rows else ""

    def _read_catalog(self):
        from ..engine import ENGINE
        mic, voices = {}, {}
        try:
            mic=ENGINE.mic() or {}
        except Exception:
            pass
        try:
            with urllib.request.urlopen("http://127.0.0.1:9880/voices",timeout=3) as r:
                voices=json.load(r)
        except Exception:
            pass
        return mic,voices

    @work(thread=True,exclusive=True,group="setup-discovery")
    def _discover(self):
        mic,voices=self._read_catalog()
        call_ui(self.app,self._catalog_result,mic,voices)

    def _catalog_result(self,mic,voices):
        if not self.is_attached:
            return
        self._mic_cache,self._voice_cache=mic,voices
        self._catalog_ready=True
        cur=(mic.get("current") or {}).get("idx")
        if 1 not in self._sels:
            self._sels[1]=next((i for i,e in enumerate(self._input_rows()) if e["idx"]==cur),0)
        if 3 not in self._sels:
            from ..store import STORE
            who=(STORE.get("stats") or {}).get("persona")
            self._sels[3]=self._voice_rows().index(who) if who in self._voice_rows() else 0
        if not self._busy:
            if self._message.startswith("Refreshing"):
                self._message="Device discovery refreshed."
            self.refresh(recompose=True)

    def action_retry(self):
        if not self._busy:
            self._message="Refreshing detected devices and voices…"
            self._discover()
            self.refresh(recompose=True)

    def _model_options(self):
        from ..store import STORE
        stats=STORE.get("stats") or {}
        local=((stats.get("activity") or {}).get("provider") or {}).get("local") or {}
        model=local.get("display_model") or local.get("model") or "Auto-detect model from local URL"
        live=local.get("state")=="ready"
        return [("Local provider",str(model)+" · no cloud fallback",
                 "online" if live else "not verified"),
                ("Cloud provider","Configure base, model and key: starlight provider configure cloud",
                 "user-selected remote API")]

    def _budget(self):
        from ..store import STORE
        stats=STORE.get("stats") or {}
        local=((stats.get("activity") or {}).get("provider") or {}).get("local") or {}
        return {"ctx_tokens":local.get("context") if local.get("state")=="ready" else None}

    # ── apply ─────────────────────────────────────────────────────
    def _request(self,port,path,payload):
        if _FROZEN:
            return True
        try:
            if port == 8760 and path == "/config":
                try:
                    from ...runtime_control import post_config
                except ImportError:
                    from runtime_control import post_config
                data = post_config(payload, timeout=8)
            else:
                req=urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                     data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"})
                with urllib.request.urlopen(req,timeout=8) as response:
                    data=json.load(response)
            if not isinstance(data,dict) or data.get("error") or data.get("ok") is False or data.get("status") in ("error","failed"):
                return False
            if path=="/config":
                changed=data.get("changed") or {}
                for key,value in payload.items():
                    if key=="verify":
                        if changed.get("verify.enabled") is not value.get("enabled"):
                            return False
                    elif changed.get(key)!=value:
                        return False
            if path=="/voice/enable":
                return data.get("enabled") is True and data.get("voice")==payload.get("voice")
            return data.get("status")=="ok" or data.get("ok") is True
        except Exception:
            return False

    def _post(self,path,payload):
        return self._request(8760,path,payload)

    def _voice_post(self,path,payload):
        return self._request(9880,path,payload)

    def _apply(self):
        if self.step == 1:
            idx=self._mic_index()
            if idx is None:
                return "✗ No microphone selected. R retries discovery."
            current=(self._mic_cache.get("current") or {}).get("idx")
            if idx!=current and not self._post("/mic",{"device":idx}):
                return "✗ Microphone was not saved. Retry when the voice service is online."
            self._chosen_mic=idx
            self.applied.append(f"microphone → idx {idx}")
            return "✓ Microphone selected" if idx==current else "✓ Microphone saved · service restarts"
        if self.step == 2:
            if not self._post("/config",{"listen_all":True,"verify":{"enabled":False}}):
                return "✗ Direct listening could not be saved. Retry when the voice service is online."
            self.applied.append("direct listening · no wake word or verification")
            return "✓ Direct listening configured"
        if self.step == 3:
            voice=self._voice_id()
            if not voice:
                return "✗ No voice selected. R retries discovery."
            if not self._voice_post("/voice/enable",{"voice":voice}) or not self._post("/config",{"persona":voice}):
                return "✗ Voice selection failed. Retry when both services are online."
            self._chosen_voice=voice
            self.applied.append(f"voice → {voice}")
            return f"✓ Voice → {voice}"
        if self.step == 4:
            mode="omni" if self.sel==1 else "local"
            # Selection is independent of the bundled llama.cpp service.
            # External providers are configured/tested in the provider CLI.
            if not self._post("/config",{"llm_mode":mode}):
                return "✗ Provider selection could not be saved. Retry when the engine is online."
            self.applied.append("cloud provider" if mode=="omni" else "local inference")
            return "✓ Cloud provider selected · test configuration in F5/CLI" if mode=="omni" else "✓ Local inference selected"
        return ""

    # ── frame ─────────────────────────────────────────────────────
    def compose(self) -> ComposeResult:
        with Vertical(id="setup-stack"):
            # the kit's SETUP screen uses the SMALL wordmark: the tracked
            # name + the subtitle, and NO ✦ flourish row (kit
            # screens.py:244 — Wordmark(sub, small=True))
            yield Wordmark("first-run setup · about 2 minutes", small=True,
                           id="setup-mark")
            yield Stepper(STEPS, self.step, id="setup-steps")
            with Horizontal(id="setup-body"):
                if self.step == 0:
                    with card("Welcome", "about 2 minutes", id="setup-wide"):
                        yield Static(self._welcome_text())
                elif self.step == 1:
                    # the kit's microphone step (screens.py:SetupScreen):
                    # the device list AND the live level check
                    with Horizontal(id="setup-mic-row"):
                        with card("Microphone",
                                  f"pipewire · {len(self._mic_options())} found",
                                  id="setup-mics"):
                            yield Choices(self._mic_options(), self.sel,
                                          "the mic she hears on · enter "
                                          "applies (restarts)",
                                          on_select=self._on_select)
                        with card("Level check", "live", id="setup-level"):
                            yield LevelCheck(**self._level_args())
                elif self.step == 2:
                    with card("Listening mode", "local · no wake word", id="setup-wake"):
                        yield Choices(self._wake_options(), self.sel,
                                      "Enter saves direct conversation mode",
                                      on_select=self._on_select)
                elif self.step == 3:
                    with card("Voice", "select your assistant", id="setup-voice"):
                        yield Choices(self._voice_options(), self.sel,
                                      "the voices the engine serves",
                                      on_select=self._on_select)
                elif self.step == 4:
                    with card("Model", "OpenAI-compatible · local or cloud",
                              id="setup-model"):
                        yield Choices(self._model_options(), self.sel,
                                      "Configure base/model/key with starlight provider configure local or cloud",
                                      on_select=self._on_select)
                else:
                    with card("Ready", "", id="setup-done"):
                        yield Static(self._done_text())
            yield Static(Text(self._message or ("Applying…" if self._busy else ""),
                              style="bold"), id="setup-status")
            yield Static(self._nav_text(), id="setup-nav")

    def _on_select(self, index: int) -> None:
        """The radio moved (the widget owns the cursor, the screen the
        selection — the frame is rebuilt on every step change)."""
        self.sel = index

    def _level_args(self) -> dict:
        """The level check's numbers — the engine's own readings.

        The kit's card is in dB (noise floor / speech peak / clipping /
        echo / wake test), so the values are dBFS off the live capture
        rather than the raw ratios.
        """
        from ..store import STORE
        stats = STORE.get("stats") or {}
        cap = stats.get("capture") or {}
        gate = (STORE.get("vad_debug") or {}).get("vad_gate") or {}
        level = float(cap.get("rms") or 0.0)
        peak = float(cap.get("peak") or 0.0)
        speaking = gate.get("is_speech")
        db = _dbfs(peak)
        floor = _dbfs(level)
        # an absent reading is "—", not "— dBFS"
        db_s = f"{db} dBFS" if db != "—" else "—"
        floor_s = f"{floor} dBFS" if floor != "—" else "—"
        checks = [
            ("noise floor", floor_s,
             "quiet room" if level < 0.02 else "noisy",
             "ok" if level < 0.02 else "warn"),
            ("speech peak", db_s,
             "good headroom" if peak < 0.9 else "clipping",
             "ok" if peak < 0.9 else "bad"),
            ("clipping", "none" if peak < 1.0 else "yes",
             "" if peak < 1.0 else "too hot",
             "ok" if peak < 1.0 else "bad"),
            ("echo", "—", "not measured here", "next"),
            ("speech detection","speech" if speaking else "silence" if speaking is not None else "—",
             "FireRed VAD","ok" if speaking else "next"),
        ]
        if level <= 0.0:
            verdict = "speak naturally — no signal yet"
        elif level < 0.08:
            verdict = "a bit quiet — closer to the mic"
        elif level > 0.9:
            verdict = "too loud — she will hear clipping"
        else:
            verdict = "good level — keep it like this"
        return {"line": "Speak naturally", "level": level, "peak": peak,
                "checks": checks, "verdict": verdict, "db": True}

    def _refresh_level(self) -> None:
        """The level check is live: the numbers move while you speak."""
        with contextlib.suppress(Exception):
            w = self.query_one(LevelCheck)
            w.__dict__.update(self._level_args())
            w.refresh()

    def _welcome_text(self):
        p=pal(self.app)
        t=Text("Welcome to Starlight.\n",style=f"bold {p['text']}")
        t.append("Your local, real-time voice assistant. No account or password required.\n\n",
                 style=p["muted"])
        for k,v in (("01  Microphone","Choose your input and check its live level."),
                    ("02  Listening","Speak naturally. No wake word or speaker verification."),
                    ("03  Voice","Choose Moonlight or Zero Two."),
                    ("04  Model","Use the configured local language model."),
                    ("05  Finish","Save setup on this account; next launch goes straight to the dashboard.")):
            t.append(f"  {k:<19}",style=f"bold {p['lav']}")
            t.append(v+"\n",style=p["text"])
        t.append("\n  Esc postpones setup; F5 lets you reopen it later.\n",style=p["muted"])
        t.append(f"  Host: {platform.system()} · {platform.machine()}",style=p["faint"])
        return t

    def _done_text(self):
        p=pal(self.app)
        t=Text("Ready to finish.\n",style=f"bold {p['mint']}")
        t.append("Press Enter to save your setup and open the dashboard.\n\n",style=p["text"])
        for line in dict.fromkeys(self.applied):
            t.append("  ✓ "+line+"\n",style=p["mint"])
        t.append("\nSpeak naturally once the services are ready.\n",style=p["muted"])
        t.append("You can revisit setup from F5 at any time.",style=p["faint"])
        return t

    def _nav_text(self):
        p=pal(self.app)
        t=Text(f"Step {self.step+1}/{len(STEPS)}  ·  ",style=p["muted"])
        for k,d in (("esc","back / later"),("↑↓","choose"),("r","refresh"),("enter","finish" if self.step==len(STEPS)-1 else "next")):
            t.append_text(key_hint(k,d,p))
            t.append("  ")
        return t

    # ── keys ──────────────────────────────────────────────────────
    def on_mount(self) -> None:
        # the level check is live while the step is up
        self.set_interval(0.5, self._refresh_level)
        if not _FROZEN:
            self._discover()
        # the screen's own title, like the boot splash's
        self._prev_title = getattr(self.app, "title", "")
        self.app.title = "Starlight · setup"

    def on_unmount(self) -> None:
        prev = getattr(self, "_prev_title", "")
        if prev:
            self.app.title = prev

    def action_sel_up(self) -> None:
        if self._busy:
            return
        with contextlib.suppress(Exception):
            self.query_one(Choices).move(-1)

    def action_sel_down(self) -> None:
        if self._busy:
            return
        with contextlib.suppress(Exception):
            self.query_one(Choices).move(1)

    def action_step_back(self) -> None:
        if self._busy:
            return
        self._message=""
        if self.step <= 0:
            self.app.pop_screen()
            self.app.call_after_refresh(self.app._restore_workspace_layout)
            return
        self.step -= 1
        self.refresh(recompose=True)

    def action_step_fwd(self):
        if self._busy:
            return
        if self.step == len(STEPS)-1:
            if not mark_setup_done(mic=self._chosen_mic,voice=self._chosen_voice,
                                   applied=list(dict.fromkeys(self.applied))):
                self._message="✗ Setup could not be saved. Check disk space and state-directory permissions; Enter retries."
                self.refresh(recompose=True)
                return
            self.app.pop_screen()
            self.app.call_after_refresh(self.app._restore_workspace_layout)
            return
        if self.step==0:
            self._apply_result("")
            return
        if _FROZEN:
            self._apply_result(self._apply())
            return
        self._busy=True
        self._message="Applying configuration…"
        self.refresh(recompose=True)
        self._apply_worker()

    @work(thread=True,exclusive=True,group="setup-apply")
    def _apply_worker(self):
        try:
            ack=self._apply()
        except Exception as exc:
            ack=f"✗ Configuration failed: {type(exc).__name__}"
        call_ui(self.app,self._apply_result,ack)

    def _apply_result(self,ack):
        self._busy=False
        if not self.is_attached:
            return
        self._message=ack
        if ack.startswith("✗"):
            self.refresh(recompose=True)
            return
        if self.step==3 and self._chosen_voice and not _FROZEN:
            from ..persona import PERSONA
            try:
                PERSONA.set(self._chosen_voice,notify_engine=False)
            except OSError as exc:
                state = "save result unconfirmed" if getattr(exc,"committed",False) else "save failed"
                self._message=f"✗ Persona {state}. Review the current preference before retrying."
                self.refresh(recompose=True)
                return
        self.step+=1
        if self.step==4:self.sel=0
        self.refresh(recompose=True)
