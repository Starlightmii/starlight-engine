"""F8 Live STT — Textual port of engines/asr/live_stt_terminal.py.

The realtime transcription terminal, native to the dashboard shell:
  · status chip line — PAUSED/LINKING/HEARING/LISTENING, each a distinct
    glyph+color, followed by the rolling partial (updates in place)
  · viz band — rolling rms waveform (▁▂▃…█, 12s window) over a VAD
    gate band (speech vs room tone, colored by the adaptive threshold)
  · config strip — backend · 16k · chunk · mic device · gate · legend
  · session stats: utts, words, w/min, p50/p95 partial latency
    ("n/a (0 utts)" until samples exist — never 0ms), session clock
  · finals scrollback in one RichLog: dim mm:ss timestamp column,
    green text, per-utt latency + words chip, speaker-label tinting
    when the ASR emits diarization tags, red lines for ws errors
  · keys: P pause · C clear · B gpu↔cpu swap (F3/F5's asr_device
    cycle, confirm-guarded) · X export bench log

Threads ported 1:1 from live_stt_terminal.py: MicCapture (arecord
pipewire → PCM16) + ASRClient (WS ws://127.0.0.1:8765/ws →
{"partial"|"final"}). Threads mutate plain state only; a 200ms UI
interval renders it — per-tick labels are fixed-width (reflow lesson).

The ASR device (Settings ▸ PIPELINE ▸ ASR device) swaps parakeet-asr
(GPU) ↔ parakeet-cpu behind the SAME WS contract — this page just
reconnects; the header probe shows which backend answered.
"""
from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
import urllib.request
from collections import deque

from typing import TYPE_CHECKING, cast

from rich.markup import escape
from rich.text import Text

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widget import Widget
from textual.widgets import RichLog, Sparkline, Static

from .. import theme
from ..engine import ENGINE
from . import settings as _settings
if TYPE_CHECKING:                      # app owns flash (cast gate)
    from ..app import StarlightApp

WS_URI = "ws://127.0.0.1:8765/ws"
ADMIN = "http://127.0.0.1:8766/health"
SAMPLE_RATE = 16000
CHUNK_BYTES = 3200
ALSA_DEV = "pipewire"  # shares mic with capture_daemon (live_stt_terminal §ALSA)
VU_HI = 28000.0

# diarization tags any backend in this stack might emit — tint the whole
# final line with the speaker's hue when one is present (none today)
_SPEAKERS = (theme.FLUX, theme.PULSE, theme.HEALTHY, theme.WAITING)
_SPK_RE = re.compile(r"^\s*\[?(?:speaker|spk)[\s_]*(\d+)\]?\s*:\s*", re.I)


def _fmt_mmss(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _chunk_rms(pcm: bytes) -> float:
    """Per-chunk RMS (PCM16 LE) for the adaptive end-of-utterance detector.

    Mirrors MicCapture's numpy RMS so thread-side and client-side numbers
    share a scale; falls back to pure-python when numpy is missing.
    """
    try:
        import numpy as _np
        return float(_np.sqrt(_np.mean(
            _np.frombuffer(pcm, dtype=_np.int16).astype(_np.float64) ** 2)))
    except Exception:
        import struct as _s
        vals = _s.unpack(f"<{len(pcm) // 2}h", pcm[:len(pcm) - len(pcm) % 2])
        return (sum(v * v for v in vals) / max(len(vals), 1)) ** 0.5


def _quiet_thr(quiet: deque) -> float:
    """Adaptive speech threshold from room-tone samples.

    p90 * 1.15 + 600 — wide enough that 18k-RMS ambient sits below it and
    direct speech clears it; a fixed ceiling would either never end an
    utterance in this room or chop every word in a quiet one.
    Until ~20 samples land (first seconds), return a deliberately-high
    sentinel so warmup can never chop an utterance.
    """
    if len(quiet) < 20:
        return 32000.0
    s = sorted(quiet)
    p90 = s[int(len(s) * 0.9) - 1]
    return max(p90 * 1.15 + 600.0, 1500.0)


def _die_with_parent() -> None:
    """PR_SET_PDEATHSIG — kernel SIGTERMs arecord if this app dies.

    MicCapture is a daemon thread, so a normal interpreter exit never
    runs its cleanup: without this, quitting the TUI orphans arecord
    and it keeps holding the mic.
    """
    import ctypes
    import signal
    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    libc.prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


class _State:
    """Shared thread→UI state; threads write, the render tick reads."""

    def __init__(self) -> None:
        self.partial = ""
        self.rms = 0.0
        self.connected = False
        self.paused = False
        self.t0 = time.monotonic()          # session clock origin
        self.lat: deque = deque(maxlen=60)      # per-partial ms vs utt start
        self.finals: deque = deque(maxlen=60)   # (text, ms) — drained by UI
        self.errors: deque = deque(maxlen=12)   # strings — drained by UI
        self.quiet: deque = deque(maxlen=100)   # room-tone rms → adaptive
        # end-of-utterance threshold (18k-RMS ambient room: fixed thresholds
        # either never fire or always fire — see _quiet_thr)
        self.ring: deque = deque(maxlen=120)    # display rms (0..1), 12s
        self.utts = 0
        self.words = 0
        # monotonic totals — len(deque) PINS at maxlen once it wraps, so
        # the UI's drain cursor must track total-seen, not len()
        self.n_finals = 0
        self.n_errors = 0


class MicCapture(threading.Thread):
    """arecord → queue (live_stt_terminal parity; loop-reconnect)."""

    def __init__(self, out_q: queue.Queue, st: _State) -> None:
        super().__init__(daemon=True)
        self.q = out_q
        self.st = st
        self.proc: subprocess.Popen | None = None

    def run(self) -> None:
        cmd = ["arecord", "-D", ALSA_DEV, "-f", "S16_LE", "-r",
               str(SAMPLE_RATE), "-c", "1", "-t", "raw", "-q"]
        import numpy as np
        while True:
            try:
                self.proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, bufsize=CHUNK_BYTES * 8,
                    preexec_fn=_die_with_parent)
                while True:
                    data = self.proc.stdout.read(CHUNK_BYTES) if self.proc.stdout else b""
                    if not data:
                        raise RuntimeError("arecord EOF")
                    if self.st.paused:
                        continue
                    arr = np.frombuffer(data, dtype=np.int16)
                    if arr.size:
                        self.st.rms = float(
                            (arr.astype(np.float32) ** 2).mean() ** 0.5)
                        # display scale 0..1 (rel 28k int16 ≈ loud speech);
                        # the F4/F8 unit fight: raw int16 rms read 284
                        # here and 0.072 on F4's /stats — same word, two
                        # scales. Normalize at the door, once.
                        self.st.ring.append(
                            min(self.st.rms / VU_HI, 1.0))
                    try:
                        self.q.put_nowait(data)
                    except queue.Full:
                        pass
            except Exception as e:
                self.st.errors.append(f"capture: {e}")
                self.st.n_errors += 1
                if self.proc:
                    try:
                        self.proc.kill()
                    except Exception:
                        pass
                time.sleep(1.0)

class ASRClient(threading.Thread):
    """WS client loop — live_stt_terminal's ASRClient, state-dict variant."""

    def __init__(self, audio_q: queue.Queue, st: _State) -> None:
        super().__init__(daemon=True)
        self.audio_q = audio_q
        self.st = st

    def run(self) -> None:
        import asyncio
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._main())
        finally:
            self.loop.close()

    async def _main(self) -> None:
        import asyncio as _aio
        import websockets
        backoff = 1.0
        while True:
            try:
                # CPU backend can take ~16s to emit the first partial of a
                # long utterance (decode ~3x realtime); a tight 20s client
                # ping timeout aborted the session right as text started
                # flowing — the "CPU loads but never transcribes" bug.
                async with websockets.connect(WS_URI, ping_interval=25,
                                              ping_timeout=90,
                                              max_queue=128) as ws:
                    self.st.connected = True
                    self.st.errors.append(f"connected {WS_URI}")
                    backoff = 1.0
                    await self._session(ws)
            except Exception as e:
                self.st.connected = False
                self.st.errors.append(f"ws: {e}")
                self.st.n_errors += 1
                await _aio.sleep(backoff)
                backoff = min(backoff * 1.5, 8.0)

    async def _session(self, ws) -> None:
        import asyncio
        recv_q: asyncio.Queue = asyncio.Queue()
        stop = asyncio.Event()

        async def receiver() -> None:
            try:
                while not stop.is_set():
                    msg = await ws.recv()
                    try:
                        data = json.loads(msg)
                    except Exception:
                        continue
                    if "partial" in data:
                        recv_q.put_nowait(("partial", data["partial"]))
                    elif "final" in data:
                        recv_q.put_nowait(("final", data["final"]))
            except Exception as e:
                self.st.errors.append(f"ws recv: {e}")
                self.st.n_errors += 1

        rcv = asyncio.create_task(receiver())
        utt_t0: float | None = None
        last_voice_t = 0.0    # last chunk that cleared the quiet floor
        awaiting_final = False  # end marker sent → next {final} belongs to us
        try:
            last_send = 0.0
            last_pcm_t = time.monotonic()   # last time audio entered the q
            while True:
                # ── receive: drain every queued server event ────────────
                while True:
                    try:
                        kind, text = recv_q.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    now = time.monotonic()
                    if kind == "partial":
                        # NOISE GATE (user report: fake words from 18k-RMS
                        # ambient room): render partials only inside a
                        # voice-confirmed utterance — the energy detector
                        # (below) owns utt_t0, not the server. A partial
                        # arriving with no voiced turn is room noise the
                        # GPU server auto-segmented; drop it instead of
                        # starting a phantom utterance with 0ms latency.
                        if utt_t0 is not None:
                            self.st.partial = text
                            self.st.lat.append(min((now - utt_t0) * 1000, 2000))
                    elif awaiting_final or utt_t0 is not None:
                        if text:
                            self.st.utts += 1
                            self.st.words += len(text.split())
                            self.st.finals.append((text, self.st.lat[-1]
                                                   if self.st.lat else 0))
                            self.st.n_finals += 1
                        awaiting_final = False
                        self.st.partial = ""
                        utt_t0 = None
                # ── send: pace to realtime, but never block on a SLOW ───
                # server. CPU decode runs ~3x realtime; awaiting the send
                # inline let the queue back up while recv starved (the
                # "loaded but not transcribing on CPU" bug — queue sat
                # full, zero partials). send is fire-and-forget on a task
                # so the loop keeps draining + receiving regardless.
                now = asyncio.get_event_loop().time()
                if now - last_send >= 0.05:
                    try:
                        pcm = self.audio_q.get_nowait()
                        last_pcm_t = time.monotonic()
                    except queue.Empty:
                        # MIC IDLE → end-of-utterance: the CPU server only
                        # emits {"final"} on an explicit end marker (GPU
                        # auto-segments). 1.2s of no queued audio = the
                        # speaker stopped; send end so finals land and the
                        # partial line resets (live dictation semantics).
                        if (utt_t0 is not None
                                and time.monotonic() - last_pcm_t > 1.2
                                and self.st.partial):
                            try:
                                await asyncio.wait_for(
                                    ws.send(json.dumps({"type": "end"})),
                                    timeout=0.5)
                                utt_t0 = None
                                awaiting_final = True
                                # Utterance is OVER — wipe the rolling
                                # partial so it doesn't sit frozen above the
                                # RMS bar; the final lands in the log box
                                # below instead (2026-09-12 layout fix).
                                self.st.partial = ""
                            except Exception:
                                pass
                        await asyncio.sleep(0.02)
                        continue
                    # 2026-09-21 FINALS FIX: the queue-idle end marker above
                    # NEVER fires with a continuous pipewire feed (18k-RMS
                    # ambient room → audio_q always non-empty), so finals
                    # only ever landed on mic hiccups — words stayed stuck
                    # in the rolling partial, the big log panel stayed
                    # empty. Detect end-of-utterance by ENERGY instead:
                    # calibrate the room floor between utterances, start a
                    # turn on a voice-clearing chunk, and close the utterance
                    # after 1.2s below the floor.
                    _rms = _chunk_rms(pcm)
                    if utt_t0 is None:
                        self.st.quiet.append(_rms)
                        if _rms >= _quiet_thr(self.st.quiet):
                            utt_t0 = time.monotonic()
                            last_voice_t = utt_t0
                            self.st.quiet.clear()
                    elif _rms >= _quiet_thr(self.st.quiet):
                        last_voice_t = time.monotonic()
                    if (utt_t0 is not None
                            and time.monotonic() - last_voice_t > 1.2):
                        try:
                            await asyncio.wait_for(
                                ws.send(json.dumps({"type": "end"})),
                                timeout=0.5)
                        except Exception:
                            pass
                        utt_t0 = None
                        awaiting_final = True
                        self.st.partial = ""
                    try:
                        await asyncio.wait_for(ws.send(pcm), timeout=0.5)
                        last_send = now
                    except asyncio.TimeoutError:
                        # server backpressured — drop the pace limiter and
                        # let the next loop iteration retry immediately
                        last_send = 0.0
                    except Exception:
                        raise  # real connection error → reconnect path
                else:
                    await asyncio.sleep(0.02)
        finally:
            stop.set()
            rcv.cancel()
            try:
                await rcv
            except Exception:
                pass


def _pctl(vals, p: float) -> float:
    s = sorted(vals)
    return s[min(len(s) - 1, int(len(s) * p))] if s else 0.0


class SttPage(Widget):
    can_focus = True
    """Live transcription session. Keys: P pause · C clear."""

    BINDINGS = [("p", "pause", "Pause mic"),
                ("c", "clear", "Clear"),
                ("b", "ab", "Swap gpu/cpu"),
                ("x", "export", "Export log")]

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._st = _State()
        self._audio_q: queue.Queue = queue.Queue(maxsize=128)
        self._started = False
        # drain cursors track _State's monotonic n_finals/n_errors —
        # len(deque) pins at maxlen after wrap (old bug: lines stopped)
        self._shown_finals = 0
        self._shown_errors = 0
        self._backend: str | None = None
        self._loop_asr: bool | None = None
        self._stop = threading.Event()

    def compose(self) -> ComposeResult:
        with Vertical(id="stt-grid"):
            yield Static(" ✦ LIVE STT · :8765 ✦", id="stt-head")
            yield Static("", id="stt-cfg")
            yield Static("", id="stt-partial")
            yield Static("", id="stt-viz")
            yield Static("", id="stt-vu")
            yield Sparkline([], id="stt-spark", max_color=theme.ACCENT)
            yield Static("", id="stt-stats")
            yield RichLog(markup=False, wrap=True, id="stt-log",
                          max_lines=400)

    def on_mount(self) -> None:
        if os.environ.get("TUI4_FROZEN") == "1":
            # golden frame: no threads, no timers, deterministic body
            self.query_one("#stt-cfg", Static).update(
                "  [dim]— frozen golden frame —[/dim]")
            self.query_one("#stt-partial", Static).update(
                "  🎙 " + "—" * 52)
            self.query_one("#stt-viz", Static).update(
                "  " + theme.bar(0.0, 24, theme.DIM))
            self.query_one("#stt-vu", Static).update(
                "  " + theme.bar(0.0, 24, theme.DIM) + "  0.0 rms (0–1)")
            self.query_one("#stt-stats", Static).update(
                f"  [{theme.DIM}]asr idle — frozen golden frame"
                f"[/{theme.DIM}]")
            return
        # 5Hz paint only while visible — hidden pages don't re-render
        self._timer = self.set_interval(0.2, self._paint)
        self._timer.pause()

    def on_show(self) -> None:
        if os.environ.get("TUI4_FROZEN") == "1":
            return
        if not self._started:
            self._started = True
            MicCapture(self._audio_q, self._st).start()
            ASRClient(self._audio_q, self._st).start()
            self._probe()
        self._timer.resume()
        self._paint()

    def on_hide(self) -> None:
        if os.environ.get("TUI4_FROZEN") == "1":
            return
        self._timer.pause()

    def _probe(self) -> None:
        """Header health line: is ASR up, which device, is the loop feeding it?"""

        def health() -> dict:
            try:
                with urllib.request.urlopen(ADMIN, timeout=2) as r:
                    return json.loads(r.read())
            except Exception:
                return {}

        def loop() -> None:
            while not self._stop.is_set():
                h = health()
                stats = {}
                try:
                    with urllib.request.urlopen(
                            "http://127.0.0.1:8760/stats", timeout=2) as r:
                        stats = json.loads(r.read())
                except Exception:
                    pass
                if h.get("status") == "ok":
                    self._backend = ("GPU parakeet" if "parakeet-unified-en"
                                     in str(h.get("model", "")) else "CPU sherpa")
                else:
                    self._backend = None
                self._loop_asr = (stats.get("live_asr") or {}).get("active")
                time.sleep(2)
        threading.Thread(target=loop, daemon=True).start()

    def _final_line(self, text: str, ms: float) -> Text:
        """RichLog line: HH:MM:SS wall clock · speaker tint · text ·
        per-utt chip (latency + words) — the bench numbers ride the
        utterance row itself."""
        at = time.strftime("%H:%M:%S")
        line = Text(f"  {at} ", style=theme.DIM)
        m = _SPK_RE.match(text)
        if m:  # diarization tag present → tint the whole line
            hue = _SPEAKERS[int(m.group(1)) % len(_SPEAKERS)]
            line.append(m.group(0).rstrip() + " ", style=hue)
            line.append(text[m.end():][:70], style=hue)
        else:
            line.append(text[:70], style=theme.HEALTHY)
        words = len(text.split())
        line.append(f"  +{ms:.0f}ms · {words}w", style=theme.DIM)
        return line

    def _status_chip(self, s: _State) -> tuple[str, str, str]:
        """(glyph, style, label) for the partial-line state — paused/
        linking/hearing/listening each visually distinct (§R3.4)."""
        if s.paused:
            return "⏸", theme.WAITING, "PAUSED"
        if not s.connected:
            return "◌", theme.FAILED, "LINKING"
        if s.partial:
            return "…", theme.ACCENT, "HEARING"
        return "●", theme.HEALTHY, "LISTENING"
    def _paint(self) -> None:
        s = self._st
        # drain new log lines (threads never touch widgets directly).
        # cursors are clamped to the deque window first: while hidden the
        # timer is paused, and >maxlen arrivals would push idx negative.
        log = self.query_one("#stt-log", RichLog)
        self._shown_errors = max(self._shown_errors,
                                 s.n_errors - len(s.errors))
        self._shown_finals = max(self._shown_finals,
                                 s.n_finals - len(s.finals))
        while self._shown_errors < s.n_errors:
            idx = self._shown_errors - (s.n_errors - len(s.errors))
            e = s.errors[idx]
            self._shown_errors += 1
            log.write(Text(f"  ⚠ {e}", style=theme.FAILED))
        while self._shown_finals < s.n_finals:
            idx = self._shown_finals - (s.n_finals - len(s.finals))
            text, ms = s.finals[idx]
            self._shown_finals += 1
            log.write(self._final_line(text, ms))
        # status chip + rolling partial — glyph/color/label encode the
        # state; escape() because speech can contain Rich's [brackets].
        # fixed widths (2+1+1+9+1+48 = 62 cols) keep the 64-col band safe.
        # ROUND-3 (Moonlight spec B): label clips at 9 BEFORE padding and
        # the pad uses cell length — a >9-char label (or any wide glyph)
        # previously pushed the band past 64 and broke the right edge.
        mark, style, label = self._status_chip(s)
        label = label[:9]
        _lp = " " * max(0, 9 - len(label))
        self.query_one("#stt-partial", Static).update(
            f"  {mark} [{style} b]{label}{_lp}[/] "
            f"[{style} italic]{escape(s.partial[:48]):<48}"
            f"[/{style} italic]")
        # viz band: rolling rms waveform + VAD gate row — the 12s window
        # is the ring the MicCapture thread fills at ~10 chunks/s. Fixed
        # 72-col width; the bar chars are chosen per sample, no allocs
        # beyond the render string.
        # ponytail: 5Hz redraw of one string, not a 20fps canvas — the
        # partial line at 5Hz already reads as live; bump the timer if
        # the waveform ever feels stuttery.
        wave = list(s.ring)[-72:]
        if wave:
            chars = "▁▂▃▄▅▆▇█"
            wtxt = "".join(chars[min(int(v * 8), 7)] for v in wave)
            wcol = (theme.ACCENT if s.partial
                    else theme.HEALTHY if max(wave) > 0.15
                    else theme.MUTED)
            thr = _quiet_thr(s.quiet) / VU_HI
            gate = "".join("█" if v >= thr else "·" for v in wave)
            gcol = theme.HEALTHY if s.partial else theme.MUTED
            self.query_one("#stt-viz", Static).update(
                f"  [{wcol}]{wtxt}[/{wcol}]\n"
                f"  [{gcol}]{gate}[/{gcol}] "
                f"[{theme.MUTED}]gate {('open' if s.partial else 'closed')}"
                f"[/{theme.MUTED}]")
        else:
            self.query_one("#stt-viz", Static).update(
                f"  [{theme.DIM}]— no mic audio yet —" if s.connected
                else f"  [{theme.DIM}]— mic idle —")
        # VU
        norm = min(s.rms / VU_HI, 1.0)
        col = (theme.FAILED if norm > 0.85
               else theme.HEALTHY if norm > 0.25 else theme.WAITING)
        self.query_one("#stt-vu", Static).update(
            "  " + theme.bar(norm, 24, col) + f"  [{theme.MUTED}]"
            f"{norm:.2f} rms (0-1)[/{theme.MUTED}]")
        self.query_one("#stt-spark", Sparkline).data = list(s.lat)
        # P6/P8 config + legend strip — the bench must be reproducible:
        # backend identity rides the own probe, mic device + gate ride
        # the engine stats (same accessors F4 uses), rms scale is stated.
        # legend: the glyphs this page (and the triad) use, one dim line.
        try:
            stats = ENGINE.stats()
            mic_dev = (stats.get("mic") or {}).get("current") or \
                      (stats.get("capture") or {}).get("device_label")
            gate = "open" if (stats.get("vad") or {}).get("is_speaking") \
                   else ("armed" if (stats.get("vad") or {}).get("enabled")
                         else "off")
        except Exception:
            mic_dev, gate = None, "?"
        cfg = (f"  [{theme.MUTED}]{self._backend or 'asr ?'} · "
               f"{SAMPLE_RATE // 1000}k · chunk {CHUNK_BYTES // 2} samples"
               f" · mic {mic_dev or '?'} · gate {gate}"
               f" · rms 0-1 (rel 28k int16)[/{theme.MUTED}]\n"
               f"  [{theme.DIM}]● live  ○ idle  ✗ down  ◌ linking  "
               f"⏸ paused  … hearing — {'|'} = speech, · = room tone"
               f"[/{theme.DIM}]")
        self.query_one("#stt-cfg", Static).update(cfg)
        # stats + header health — fixed-width fields. ROUND-3 (spec C):
        # dead states use the shared offline_line; the FAILED action hint
        # (start it in F5) stays — it's guidance, not furniture.
        # P0: the DOT is triad truth — app.py's poll owns ports["8765"]
        # (which is the 8766 probe remapped) and paints the header ○/●
        # from it; the body chip reads the SAME triad so one metric can
        # no longer show two glyphs. The backend STRING stays the own
        # /health probe — that's identity (GPU parakeet vs CPU sherpa),
        # not up/down, and is only shown when the triad says up.
        tri = getattr(self.app, "_last_triad", {}) or {}
        asr_up = tri.get("asr")
        if asr_up is None:
            asr_up = self._backend is not None   # pre-poll fallback
        if asr_up and self._backend:
            head = (f"  [{theme.HEALTHY}]● asr {self._backend}"
                    f"[/{theme.HEALTHY}]")
        elif asr_up:
            head = f"  [{theme.HEALTHY}]● asr[/{theme.HEALTHY}]"
        else:
            head = ("  " + theme.offline_line("asr :8765 — start it in "
                                              "F5 ▸ ASR device (or F3)"))
        if self._loop_asr:
            head += (f"  [{theme.MUTED}]voice loop listening"
                     f"[/{theme.MUTED}]")
        elif self._backend:
            head += f"  [{theme.DIM}]voice loop idle[/{theme.DIM}]"
        if not s.connected:
            stats = "  " + theme.offline_line(":8765 — retrying")
        else:
            lat = list(s.lat)
            mins = max((time.monotonic() - s.t0) / 60, 1 / 60)
            p50 = (f"{_pctl(lat, .5):.0f}ms" if lat else "n/a")
            p95 = (f"{_pctl(lat, .95):.0f}ms" if lat else "n/a (0 utts)")
            stats = (f"  [{theme.MUTED}]⏱ {_fmt_mmss(time.monotonic() - s.t0)}"
                     f"  utts {s.utts:<4} words {s.words:<6}"
                     f"{s.words / mins:5.0f} w/min  "
                     f"p50 {p50:>11}  p95 {p95}[/{theme.MUTED}]")
            # P0: 0 samples must never render as 0ms — "instant" reads
            # as measured-fast; n/a states plainly that nothing landed yet.
        self.query_one("#stt-head", Static).update(
            " ✦ LIVE STT ✦ " + head)
        self.query_one("#stt-stats", Static).update(stats)

    def action_pause(self) -> None:
        self._st.paused = not self._st.paused
        cast("StarlightApp", self.app).flash(
            f"stt mic {'paused' if self._st.paused else 'live'}")

    def action_ab(self) -> None:
        """P5: gpu↔cpu bench swap — F3/F5's asr_device cycle is THE
        service-control path (systemctl --user stop/start of the two
        mutually-exclusive parakeet units); no new endpoint invented.
        Confirm-guarded: first press arms, second within 10s swaps —
        a model load is 90s of downtime, not a toggle to trip over."""
        app = cast("StarlightApp", self.app)
        now = time.monotonic()
        if getattr(self, "_arm_t", 0.0) and now - self._arm_t < 10.0:
            self._arm_t = 0.0
            ack = _settings.run("asr_device")
            app.flash(f"asr swap: {ack}")
        else:
            self._arm_t = now
            app.flash("press B again within 10s to swap "
                      "parakeet gpu↔cpu (model reload ~90s)")

    def action_export(self) -> None:
        """P7: append the session's finals to the bench log — same
        convention as the doctor report (~/.local/state/starlight/tui)."""
        app = cast("StarlightApp", self.app)
        path = os.path.expanduser(
            "~/.local/state/starlight/tui/stt-bench.log")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"# session {time.strftime('%F %T')} "
                        f"backend={self._backend} utts={self._st.utts}\n")
                for text, ms in self._st.finals:
                    f.write(f"{time.strftime('%H:%M:%S')}  +{ms:.0f}ms  "
                            f"{len(text.split())}w  {text}\n")
            app.flash(f"bench log → {path}")
        except OSError as e:
            app.flash(f"export failed: {e}")

    def action_clear(self) -> None:
        s = self._st
        s.lat.clear()
        s.partial = ""
        s.utts = s.words = 0
        s.t0 = time.monotonic()           # restart the session clock
        self.query_one("#stt-log", RichLog).clear()
        self._shown_finals = s.n_finals    # cursors = totals (deque may wrap)
        self._shown_errors = s.n_errors
        self._paint()
