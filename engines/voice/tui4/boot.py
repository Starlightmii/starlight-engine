"""The kit's boot checklist — measured — and the journal behind it.

`b` (or the palette) opens BootScreen: the kit's splash frame (orb ·
wordmark · the six rows · the ready bar), rebuilt from live measurements
instead of the engine's 20 s-cached service map. The startup intro feeds
the same rows into a compact status grid. For a configured local API,
fresh engine discovery takes precedence over the bundled unit's status.

`l` opens the boot log: the user journal for this stack's units since
the machine booted — journalctl, bounded, oldest-first. The header says
what the journal actually retains: on a machine whose user journal
starts hours after boot, a "since boot" window is the honest answer and
the header names the real start.

Honesty rules for the rows (kit vocabulary: done | run | wait | fail |
skip):
  * state  — systemd's ActiveState/LoadState (one batched call)
  * secs   — that unit's uptime, from its own start stamp
  * prog   — a percentage ONLY from a countable sequence in the unit's
             own log (gsv_lite's six-step voice load). No sequence in
             reach → no bar. Never a time-based fake.
"""
from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import time

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widget import Widget

from .kitwidgets import (BootList, Orb, Wordmark, call_ui, key_hint, pal)
from .pages.workers import _show_by_id, parse_journal
from .persona import PERSONA
from .store import STORE, alternate_route, service_ports

_FROZEN = os.environ.get("TUI4_FROZEN") == "1"   # no timers in a golden

UNITS = ("starlight-llm.service", "starlight-asr.service",
         "starlight-ggml-tts.service", "starlight-voice-loop.service")
SHOW_PROPS = ("Id,ActiveState,SubState,LoadState,ExecMainPID,ActiveEnterTimestamp,"
              "ActiveEnterTimestampMonotonic")

# gsv_lite logs one six-step sequence per voice load. The steps are the
# server's own words, matched as substrings; a server rewording them
# degrades the row to "no bar", never to an invented percentage.
_TTS_STEPS = ("INFO loading ", "  gpt=", "  sovits=", "Loaded GPT model",
              "Loaded SoVITS model", "INFO ready:")


# ── measurement helpers ─────────────────────────────────────────


def _uptime(seconds: float) -> str:
    """The workers page's uptime vocabulary: 3h12m · 12m04s · 45s."""
    up = max(0, int(seconds))
    h, rem = divmod(up, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m" if h else (f"{m}m{s:02d}s" if m else f"{s}s")


def _os_id() -> str:
    """The distro's short name (arch) — /etc/os-release, not platform.

    The kit's boot splash says "local voice assistant · arch · rtx 3050":
    the machine, not the persona. `platform.system()` says "linux" and
    says nothing about the distro, so read the ID out of os-release.
    """
    try:
        with open("/etc/os-release", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("ID="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return platform.system().lower()


def _gpu_name() -> str:
    """The GPU's short name (rtx 3050) — nvidia-smi, no subprocess.

    The kit names the card ("rtx 3050"). The name is read out of
    /proc/driver/nvidia (a file read, no 30 ms subprocess on the UI
    thread — the same rule gpu_split.py follows for the vram log). The
    card's full name is "NVIDIA GeForce RTX 3050 6GB Laptop GPU"; the
    kit's shape is the short "rtx 3050".
    """
    try:
        for entry in sorted(os.listdir("/proc/driver/nvidia/gpus")):
            path = os.path.join("/proc/driver/nvidia/gpus", entry,
                                "information")
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    if not line.lower().startswith("model:"):
                        continue
                    name = line.split(":", 1)[1].strip()
                    words = name.split()
                    if len(words) >= 4 and words[0] == "NVIDIA" \
                            and words[1] == "GeForce":
                        return " ".join(words[2:4]).lower()
                    return " ".join(words[:2]).lower()
    except OSError:
        pass
    return ""


def subtitle() -> str:
    """The boot splash's tagline: `local voice assistant · arch · rtx 3050`.

    The kit names the MACHINE, not the persona ("arch · rtx 3050"), and
    both halves are real facts about this host: the distro out of
    /etc/os-release and the card out of /proc/driver/nvidia. The persona
    has its own chip in the topbar; the splash is about the box.
    """
    os_id = _os_id()
    gpu = _gpu_name()
    return f"local voice assistant · {os_id}" + (f" · {gpu}" if gpu else "")


def _run(cmd: list[str], timeout: float = 8) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout).stdout or ""
    except Exception:
        return ""


def _json_records(out: str) -> list[dict]:
    """journalctl -o json → records oldest-first.

    journalctl's own order is not trustworthy once `-n`/`--grep` are in
    play (the same-second group came back reversed on this box), so the
    window is sorted on each record's own timestamp.
    """
    recs = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line == "active":
            continue
        try:
            recs.append(json.loads(line))
        except (TypeError, ValueError):
            continue
    recs.sort(key=lambda r: int(r.get("__REALTIME_TIMESTAMP") or 0))
    return recs


def _unit_infos(units=UNITS) -> dict[str, dict]:
    """One systemd batch. A missing unit retains its own unknown state."""
    out = _run(["systemctl", "--user", "show", *units,
                f"-p{SHOW_PROPS}", "--no-pager"])
    return _show_by_id(out)


def _state(info: dict) -> str:
    if info.get("LoadState") == "not-found":
        return "skip"
    return {"active": "done", "activating": "run",
            "failed": "fail"}.get(info.get("ActiveState", ""), "wait")


def _tts_load(recs: list[dict]) -> tuple[str | None, int, float]:
    """(voice being loaded, steps seen, epoch the load started).

    The row is "run" while the server is between its `loading <voice>`
    line and `ready:`; the step count is the honest fraction and the
    start stamp is the honest elapsed time.
    """
    lines = [str(r.get("MESSAGE") or "") for r in recs]
    start = -1
    for i, msg in enumerate(lines):
        if _TTS_STEPS[0] in msg:
            start = i
    if start < 0:
        return (None, 0, 0.0)
    tail = "\n".join(lines[start:])
    if _TTS_STEPS[-1] in tail:
        return (None, len(_TTS_STEPS), 0.0)   # the load finished — done
    seen = sum(1 for step in _TTS_STEPS if step in tail)
    voice = lines[start].split(_TTS_STEPS[0], 1)[1].split(" (", 1)[0]
    try:
        at = int(recs[start].get("__REALTIME_TIMESTAMP") or 0) / 1e6
    except (TypeError, ValueError):
        at = 0.0
    return (voice.strip() or None, seen, at)


def _voice() -> str:
    """The current persona's TTS voice id (voices.yaml), qiqi as fallback."""
    try:
        from engines.voice.persona import voice_for
        return voice_for(PERSONA.current.key)
    except Exception:
        return PERSONA.current.key


def _local_check(stats, fallback):
    """A configured local server can run independently of our systemd unit."""
    activity = stats.get("activity")
    provider = activity.get("provider") if isinstance(activity, dict) else None
    if not isinstance(provider, dict):
        return fallback
    if provider.get("provider") != "local":
        provider = provider.get("local")
        if not isinstance(provider, dict):
            return fallback
    if activity.get("stale") or STORE.sample_age("stats") > 6 or STORE.get("core_up") is False:
        return ("local api", "Awaiting fresh model status", "wait", "", None)
    state = provider.get("state")
    if state == "unavailable":
        return ("local api", "Model unavailable · F5 settings", "fail", "", None)
    if state == "detecting":
        return ("local api", "Detecting model", "run", "", None)
    model = provider.get("display_model") or provider.get("model")
    if state == "ready" and model:
        return ("local api", " ".join(str(model).split())[:64], "done", "", None)
    return fallback


def boot_snapshot() -> tuple[list[tuple], str, bool]:
    """(rows, uptime label, voice loop up) — every cell measured.

    rows are the kit's `(name, detail, state, secs, prog)`: the four
    units systemd can speak for, plus the three facts only the engine
    publishes (wake thresholds, the VAD backend, the capture device).
    """
    latest = STORE.get("stats") or {}
    stats = latest if STORE.sample_age("stats") <= 6 and STORE.get("core_up") is not False else {}
    asr_port, tts_port = service_ports(stats)
    legacy = asr_port == 8765
    asr_unit = "parakeet-asr.service" if legacy else UNITS[1]
    infos = _unit_infos((UNITS[0], asr_unit, UNITS[2], UNITS[3]))
    power = stats.get("power") or {}
    components = power.get("components") or {}
    now = time.monotonic()

    def uptime_of(unit: str) -> str:
        info = infos.get(unit) or {}
        if not info.get("ActiveEnterTimestamp"):
            return ""        # no real stamp — never fake an uptime
        try:
            mono = int(info.get("ActiveEnterTimestampMonotonic", ""))
        except (TypeError, ValueError):
            return ""
        return _uptime(now - mono / 1e6)

    def unit_row(name: str, unit: str, detail: str) -> tuple:
        """(name, detail, state, secs, prog) straight from systemd."""
        info = infos.get(unit) or {}
        state = _state(info)
        key = {UNITS[0]: "llm", asr_unit: "stt", UNITS[2]: "tts"}.get(unit)
        if key and components.get(key) is False and info.get("ActiveState") == "inactive":
            return (name, "Off · F11 power", "skip", "", None)
        return (name, detail, state,
                uptime_of(unit) if state == "done" else "", None)

    # ── the wake gate ─────────────────────────────────────────────
    # There is NO wake-word engine here. FireRed (omnivad) decides
    # speech vs silence; the ASR transcribes; the TRANSCRIPT is matched
    # against the editable word list (engines/voice/wake_words.py) and a
    # match is what makes her answer. So the row is the word list, not a
    # model, and the "models_loaded" the ONNX detector publishes is the
    # legacy audio path (bypassed in listen-all mode — its scores sit
    # at 0.0). The kit's cell reads "moonlight · zero_two" (the two
    # personas it fakes); ours is the two personas we actually load
    # words for, and the state is the ASR being up to produce the
    # transcript the words are matched against.
    wake = (stats.get("wake") or {}).get("threshold") or {}
    words = stats.get("wake_words") or {}
    if not isinstance(words, dict):
        words = {}
    personas = [k for k, v in words.items() if isinstance(v, list) and v]
    if personas:
        wake_detail = " · ".join(personas)
    else:
        # no published word list: fall back to the personas the engine
        # names at all, so the cell is never empty-but-lying
        models = (stats.get("wake") or {}).get("models_loaded") or []
        wake_detail = " · ".join(str(m) for m in models) if models else (
            " · ".join(wake) if wake else "not measured")
    asr_up = _state(infos.get(asr_unit) or {}) == "done"
    loop_up = _state(infos.get(UNITS[3]) or {}) == "done"
    # the gate is the TRANSCRIPT MATCH, which runs in the voice loop
    # (voice_loop.py Phase 1b) — so the row is armed when the loop is up
    # AND the ASR that produces the transcript is up AND a word list is
    # published. Its age is the loop's uptime, not a model's.
    wake_state = "done" if (loop_up and asr_up and personas) else "wait"
    wake_secs = uptime_of(UNITS[3]) if wake_state == "done" else ""
    cap = stats.get("capture") or {}
    dev = cap.get("device_label") or cap.get("device")
    rate = cap.get("native_rate")
    # the kit's cell names the SOURCE ("pipewire default"); ours names
    # the source AND the rate it is captured at — the engine's own
    # device_label ("default" is the PipeWire default source, "analog"
    # is the raw line-in) plus the rate it actually opened.
    mic_detail = (f"{dev} · {int(rate) / 1000:.0f} kHz"
                  if dev and isinstance(rate, (int, float)) and rate
                  else str(dev or "not measured"))
    tele = stats.get("vad_telemetry") or {}
    vad = stats.get("vad") or {}
    backend = tele.get("backend") or (vad.get("source") if vad.get("loaded") else None)
    debug_gate = (STORE.get("vad_debug") or {}).get("vad_gate") or {}
    frame_ms = tele.get("mean_frame_ms_current") or debug_gate.get("mean_frame_ms")
    # the kit's shape: "FireRed · cpu" — the backend's short name (the
    # engine publishes "FireRed (omnivad/NCNN)") and the DEVICE it runs
    # on. The gate is native ncnn (no CUDA, no Vulkan) inside the voice
    # loop, so the VAD is the CPU's job; the measured frame cost rides
    # in the same cell after it.
    backend = str(backend).split(" ")[0].split("(")[0].strip() if backend else None
    vad_detail = (f"{backend} · cpu" if backend else "not measured")
    if isinstance(frame_ms, (int, float)) and frame_ms > 0:
        vad_detail += f" · {float(frame_ms):.1f} ms/frame"

    # gsv_lite: a voice load in progress is a real "run" row with a real
    # fraction (the kit's own row shape: "loading …" + a % bar) and a
    # real elapsed time
    tts_info = infos.get(UNITS[2]) or {}
    pid = tts_info.get("ExecMainPID", "")
    match = [f"_PID={pid}"] if pid.isdecimal() and int(pid) > 0 else []
    tts_log = ""
    tts_host = alternate_route(stats, tts_port)
    if not tts_host and tts_info.get("ActiveState") in ("active", "activating"):
        tts_log = _run(["journalctl", "--user", "-b", "-u", UNITS[2], *match, "-n", "300",
                        "-o", "json", "--no-pager", "-q"], timeout=6)
    loading_voice, steps, started = _tts_load(_json_records(tts_log))
    if tts_host:
        tts_row = ("gsv_lite tts", "Custom route · " + tts_host, "skip", "", None)
    elif loading_voice:
        # the kit's own wording for a load in flight ("loading sovits
        # weights · :9885") — ours adds the voice the server is loading
        tts_row = ("gsv_lite tts",
                   f"loading sovits weights · {loading_voice} · :9880", "run",
                   _uptime(time.time() - started) if started else "",
                   min(1.0, steps / len(_TTS_STEPS)))
    else:
        tts_row = unit_row("gsv_lite tts", UNITS[2],
                           f"sovits {_voice()} · :9880")

    direct = stats.get("wake_scoring") == "off" or stats.get("listen_all")
    mic_state = "done" if dev and cap.get("running", True) else "wait"
    if stats.get("mic_muted") or stats.get("mic_user_muted"):
        mic_detail, mic_state = "Paused · " + mic_detail, "skip"
    llm_row = unit_row("llama.cpp", UNITS[0], "Local service · model not confirmed")
    if alternate_route(stats, 8081) or llm_row[2] != "skip" or components.get("llm") is not False:
        llm_row = _local_check(latest, llm_row)
    asr_name = "parakeet asr" if legacy else "granite asr"
    asr_row = unit_row(asr_name, asr_unit, "Legacy service · :8765" if legacy else "Granite CPU · :8780")
    if host := alternate_route(stats, asr_port):
        asr_row = (asr_name, "Custom route · " + host, "skip", "", None)
        wake_state, wake_secs = "skip", ""
    rows = [
        llm_row,
        asr_row,
        (("conversation", "Direct mode · no wake word", "done" if loop_up else "wait",
          uptime_of(UNITS[3]) if loop_up else "", None) if direct else
         ("wake words", wake_detail, wake_state, wake_secs, None)),
        tts_row,
        ("vad", vad_detail, "done" if backend else "wait", "", None),
        ("microphone", mic_detail, mic_state, "", None),
    ]
    return rows, "up " + _uptime(now), loop_up


def _boot_epoch() -> float:
    """The machine's boot time (wall clock) from /proc/stat's btime."""
    try:
        with open("/proc/stat", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("btime "):
                    return float(line.split()[1])
    except (OSError, ValueError):
        pass
    return time.time() - time.monotonic()


def _tidy(row: tuple[str, str, str, str]) -> tuple[str, str, str, str]:
    """(at, level, component, message) — the journal's own words, once.

    systemd's transient user units are instances ("run-r11.service"), so
    the identifier column reads "run" on every line. The component the
    daemon names in the message ("[moonlight.pipeline]") is the useful
    one, and the message repeats the stamp and the level the row
    already shows.
    """
    at, level, src, msg = row
    # a bracketed token is a component only if it looks like one — an
    # error's "[Errno 32]" is not a name
    found = re.search(r"\[([A-Za-z][\w.\-]*)\]", msg)
    comp = found.group(1) if found else src
    body = re.sub(r"^\d\d:\d\d:\d\d\s+", "", msg)
    body = re.sub(r"^(INFO|WARN|ERROR|DEBUG|CRIT|NOTICE|TRACE):\s*", "", body)
    return (at, level, comp, body)


def boot_log(limit: int = 200) -> tuple[str, list[tuple[str, str, str, str]]]:
    """(header, rows) — the newest journal window of this boot.

    `-n` keeps the TAIL of the window, so the header says "last N lines"
    rather than pretending the rows start at the boot. HH:MM:SS stamps:
    the window can span hours, so MM:SS would repeat.
    """
    boot = _boot_epoch()
    units = [a for unit in UNITS for a in ("-u", unit)]
    out = _run(["journalctl", "--user", "--since", f"@{int(boot)}",
                *units, "-n", str(limit), "-o", "json", "--no-pager",
                "-q"], timeout=10)
    recs = _json_records(out)
    rows = [_tidy(r) for r in
            parse_journal("\n".join(json.dumps(r) for r in recs),
                          stamp="%H:%M:%S")]
    head = (f"boot {time.strftime('%H:%M:%S', time.localtime(boot))}"
            f" · last {len(rows)} lines")
    if recs:
        first = int(recs[0].get("__REALTIME_TIMESTAMP") or 0) / 1e6
        if first > boot + 120:
            # the user journal does not reach back to the boot — say so
            head += (" · journal keeps only from "
                     + time.strftime("%H:%M", time.localtime(first)))
    return head, rows


# ── screens ─────────────────────────────────────────────────────


class BootScreen(Screen):
    """The kit's boot splash, re-openable, with live measured rows."""

    BINDINGS = [("escape", "close", "Close"),
                ("b", "close", "Close"),
                ("l", "boot_log", "Boot log"),
                ("r", "refresh", "Refresh")]

    def compose(self) -> ComposeResult:
        with Vertical(id="boot-stack"):
            yield Orb(animate=not _FROZEN, id="boot-orb")
            yield Wordmark(self._subtitle(), id="boot-word")
            # the kit's own chip row (screens.py:95) — "esc skip — start
            # with what's ready" + "l boot log". "r" stays bound but
            # unadvertised: the list refreshes itself every 2.5 s.
            yield BootList(id="boot-list",
                           keys=[("esc", "skip — start with what's ready"),
                                 ("l", "boot log")])

    @staticmethod
    def _subtitle() -> str:
        return subtitle()

    def on_mount(self) -> None:
        self._prev_title = self.app.title
        self.app.title = "Starlight · boot"
        self.action_refresh()
        if not _FROZEN:
            self.set_interval(2.5, self.action_refresh)

    def action_refresh(self) -> None:
        if getattr(self, "_reading", False):
            return
        self._reading = True
        self._load()

    @work(thread=True, group="boot")
    def _load(self) -> None:
        try:
            rows, up, loop_up = boot_snapshot()
        except Exception:
            rows, up, loop_up = [], "check unavailable", False
        call_ui(self.app, self._apply, rows, up, loop_up)

    def _apply(self, rows, up, loop_up) -> None:
        self._reading = False
        try:
            self.query_one("#boot-list", BootList).set_rows(rows, up)
            ready = all(state == "done" for name, _, state, *_ in rows
                        if name in ("microphone", "granite asr", "parakeet asr"))
            self.query_one("#boot-orb", Orb).state = (
                "listening" if loop_up and ready else "idle")
        except Exception:
            pass

    def action_boot_log(self) -> None:
        self.app.push_screen(BootLogScreen())

    def on_unmount(self) -> None:
        # hand the header back to whatever page is beneath
        self.app.title = self._prev_title

    def action_close(self) -> None:
        self.app.pop_screen()


class BootLogView(Widget):
    """The boot log's rows — header, journal lines, key chips."""

    DEFAULT_CSS = "BootLogView { height: auto; }"

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.head = "reading the journal…"
        self.rows: list[tuple[str, str, str, str]] = []

    def set_data(self, head: str, rows) -> None:
        self.head, self.rows = head, rows
        self.refresh(layout=True)

    def render(self) -> Text:
        p = pal(self.app)
        t = Text(no_wrap=True, overflow="ellipsis")
        t.append(self.head, style=p["muted"])
        t.append("\n")
        t.append_text(key_hint("esc", "close", p))
        t.append("   ")
        t.append_text(key_hint("r", "refresh", p))
        t.append("\n\n")
        if not self.rows:
            t.append("the journal has nothing for this stack since boot",
                     style=p["faint"])
            return t
        for at, level, src, msg in self.rows:
            t.append((at + " ") if at else "", style=p["faint"])
            lvl_key = ("rose" if level in ("ERROR", "CRIT", "ALERT", "EMERG")
                       else "amber" if level == "WARN" else "faint")
            t.append(f"{level:<5}", style=f"bold {p[lvl_key]}")
            t.append(f"{src:<18}", style=p["lav"])
            t.append(msg + "\n",
                     style=p["text"] if level != "INFO" else p["muted"])
        return t


class BootLogScreen(ModalScreen[None]):
    """`l` — the real journal, bounded to the newest window since boot."""

    BINDINGS = [("escape", "close", "Close"),
                ("l", "close", "Close"),
                ("r", "refresh", "Refresh")]

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="bootlog-box"):
            yield BootLogView(id="bootlog-view")

    def on_mount(self) -> None:
        box = self.query_one("#bootlog-box", VerticalScroll)
        box.border_title = "boot log"
        box.focus()
        self.action_refresh()

    def action_refresh(self) -> None:
        self._load()

    @work(thread=True, exclusive=True, group="bootlog")
    def _load(self) -> None:
        head, rows = boot_log()
        call_ui(self.app, self._apply, head, rows)

    def _apply(self, head: str, rows) -> None:
        try:
            self.query_one("#bootlog-view", BootLogView).set_data(head, rows)
        except Exception:
            pass

    def action_close(self) -> None:
        self.app.pop_screen()
