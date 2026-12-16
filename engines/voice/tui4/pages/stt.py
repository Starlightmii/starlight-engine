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
  · keys: P pause · C clear · B gpu↔cpu swap (legacy backend only,
    F5's asr_device cycle, confirm-guarded) · X export bench log

F8 uses a short engine-owned captions lease. It shows the existing live
ASR partials/finals and does not send caption turns to the assistant. B
parks that lease before opening the pre-existing independent mic bench.
Leaving F8 or pressing P releases the caption lease.
"""
from __future__ import annotations

import contextlib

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

from rich.text import Text

from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets import RichLog

from .. import theme
from ..caption_session import CaptionSession
from ..engine import ENGINE
from ..store import STORE
from ..kitwidgets import (Scope, SttCaption, SttChips, SttFinals, call_ui, card)
from . import settings as _settings
if TYPE_CHECKING:                      # app owns flash (cast gate)
    from ..app import StarlightApp

WS_URI = "ws://127.0.0.1:8765/ws"
ADMIN = "http://127.0.0.1:8766/health"

# Configured backend (engine /config asr block: service :8780 | legacy :8765).
# _LAST mirrors what the page is actually talking to, for labels when the
# engine is offline mid-session (no HTTP in the 200ms paint tick).
_LAST: dict = {"label": "legacy :8765", "ws": WS_URI}


def _resolve(a: dict) -> tuple[str, str, str, bool]:
    """(ws_uri, admin_url, label, is_service) from an asr config block."""
    if a.get("backend") == "service":
        http = (a.get("service_http") or "http://127.0.0.1:8780").rstrip("/")
        ws = a.get("service_ws") or "ws://127.0.0.1:8780/v1/asr/stream"
        out = (ws, f"{http}/health/ready", "service :8780", True)
    else:
        ws = a.get("legacy_ws") or WS_URI
        out = (ws, ADMIN, "legacy :8765", False)
    _LAST.update(label=out[2], ws=out[0])
    return out


def _effective_asr() -> tuple[str, str, str, bool]:
    """(ws_uri, admin_url, label, is_service) for the configured backend.

    Engine /config first; if the voice loop is down, fall back to the
    registry's state file (live_asr.py's ~/.local/state) — the panel's
    whole job is benching ASR even when the orchestrator is off, and the
    old built-in fallback silently pointed at the dead legacy port.
    """
    try:
        cfg = _settings._get("/config") or {}
        a = cfg.get("asr") or {}
        if a.get("backend"):
            return _resolve(a)
    except Exception:
        pass
    try:
        with open(os.path.expanduser(
                "~/.local/state/starlight/asr_endpoints.json")) as f:
            a = json.load(f)
        if a.get("backend"):
            return _resolve(a)
    except Exception:
        pass
    return _resolve({"backend": "service"})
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


def _join(committed: str, provisional: str) -> str:
    """Service partial → display text (committed + trailing hypothesis)."""
    if not provisional:
        return committed
    if not committed:
        return provisional
    return f"{committed} {provisional}"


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


def _quiet_thr(quiet: deque, warmup_sentinel: bool = True) -> float:
    """Adaptive speech threshold from room-tone samples.

    p90 * 1.15 + 600 — wide enough that 18k-RMS ambient sits below it and
    direct speech clears it; a fixed ceiling would either never end an
    utterance in this room or chop every word in a quiet one.
    Until ~20 samples land (first seconds), return a deliberately-high
    sentinel so warmup can never chop an utterance — onset callers only.
    End-of-utterance callers (silence = close the turn) must NOT inherit
    the sentinel: 32000 would mean "no chunk counts as voice", so every
    turn would force-close 1.2 s after onset, mid-speech.
    """
    if len(quiet) < 20:
        return 32000.0 if warmup_sentinel else 1500.0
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
        self.partial = ""        # the whole utterance (committed+provisional)
        self.committed = ""      # the finalised prefix (never changes)
        self.provisional = ""     # the tail still being heard
        self.rms = 0.0
        self.last_close_reason = ""   # why the ASR session actually ended
        self.connected = False
        self.paused = False
        self.hidden = True      # F8 not shown: mic + WS session parked
        self.utt_open = False   # energy detector has a turn open (before the
        # first partial lands the chip has no other "hearing" signal)
        self.t0 = time.monotonic()          # session clock origin
        self.lat: deque = deque(maxlen=60)      # per-partial ms vs utt start
        self.finals: deque = deque(maxlen=60)   # (text, ms, wall) — UI drain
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
        self.sent_s = 0.0       # audio streamed to the ASR ws (seconds)
        self.drop_s = 0.0       # service: audio held back by the onset gate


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
            if self.st.hidden:      # F8 hidden: release the mic device
                if self.proc is not None:
                    try:
                        self.proc.kill()
                    except Exception:
                        pass
                    self.proc = None
                time.sleep(0.3)
                continue
            try:
                self.proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, bufsize=CHUNK_BYTES * 8,
                    preexec_fn=_die_with_parent)
                while True:
                    data = self.proc.stdout.read(CHUNK_BYTES) if self.proc.stdout else b""
                    if not data:
                        raise RuntimeError("arecord EOF")
                    if self.st.hidden:
                        break       # page left mid-read → park above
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
        self._handshaked = False   # session.created seen (service)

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
            if self.st.hidden or self.st.paused:  # no idle ASR lease while paused
                await _aio.sleep(0.5)
                continue
            connected_ok = False
            try:
                # CPU backend can take ~16s to emit the first partial of a
                # long utterance (decode ~3x realtime); a tight 20s client
                # ping timeout aborted the session right as text started
                # flowing — the "CPU loads but never transcribes" bug.
                ws_uri, _admin, _label, is_service = _effective_asr()
                t_conn = time.monotonic()
                self._handshaked = False
                async with websockets.connect(ws_uri, ping_interval=25,
                                              ping_timeout=90,
                                              max_queue=128) as ws:
                    connected_ok = True
                    self.st.connected = not is_service
                    self.st.last_close_reason = ""
                    await self._session(ws, is_service)
            except Exception as e:
                self.st.connected = False
                self.st.errors.append(f"ws: {e}")
                self.st.n_errors += 1
                await _aio.sleep(backoff)
                if connected_ok and not self._handshaked:
                    # the server answered then rejected (busy: the voice
                    # loop or a stale peer holds the ONE stream slot) —
                    # contention, not failure: retry at full pace
                    backoff = 1.0
                elif time.monotonic() - t_conn > 5.0:
                    backoff = 1.0                  # audio carried: fast retry
                else:
                    backoff = min(backoff * 1.5, 8.0)

    async def _session(self, ws, service: bool) -> None:
        import asyncio

        if service:  # starlight-asr contract: session.start MUST be first
            await ws.send(json.dumps({
                "type": "session.start",
                "audio": {"encoding": "pcm_s16le",
                          "sample_rate": SAMPLE_RATE, "channels": 1},
                "client": "starlight-tui-stt"}))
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
                    if service:
                        mtype = data.get("type")
                        if mtype == "session.created":
                            self._handshaked = True
                            self.st.connected = True
                            self.st.last_close_reason = ""
                        elif mtype == "transcript.partial":
                            recv_q.put_nowait(("partial", (
                                data.get("committed", ""),
                                data.get("provisional", ""))))
                        elif mtype == "transcript.final":
                            recv_q.put_nowait(("final", data.get("text", "")))
                        elif mtype == "session.closed":
                            # The server states WHY it closed here; without
                            # this the STT panel only ever showed a bare
                            # "received 1000 (OK)", which reads as a network
                            # blip. It is not: "server_error" means the single
                            # ASR stream slot (ASR_MAX_STREAMS=1) was already
                            # held by another client, and "idle" means we sent
                            # nothing for session_idle_s.
                            _r = data.get("reason") or "unknown"
                            if _r == "server_error":
                                _why = ("ASR stream slot busy — another client "
                                        "(voice loop / switchboard) holds the "
                                        "single :8780 stream")
                            elif _r == "idle":
                                _why = "server idle timeout (no audio sent)"
                            else:
                                _why = f"server closed session: {_r}"
                            self.st.errors.append(f"session closed: {_why}")
                            self.st.last_close_reason = _why
                            self.st.connected = False
                        elif mtype == "error" and not data.get("retryable"):
                            # backlog/timeouts are transient by contract —
                            # only hard failures (not_ready, cuda_error…)
                            self.st.errors.append(
                                f"ws error: {data.get('code')}: "
                                f"{data.get('message', '')}")
                            self.st.n_errors += 1
                    elif "partial" in data:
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
        end_msg = (json.dumps({"type": "input.commit"}) if service
                   else json.dumps({"type": "end"}))
        # Service only: idle room tone is NOT streamed (the server decodes
        # every byte — silence would burn GPU inference continuously), so
        # a 3-chunk (300 ms) pre-roll rides the local ring and flushes at
        # onset; session.update keeps the server session under its 120 s
        # idle close while the mic is quiet.
        idle_ring: deque = deque(maxlen=3)
        last_keepalive = 0.0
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
                            if isinstance(text, tuple):
                                committed, provisional = text
                            else:
                                committed, provisional = "", str(text)
                            self.st.committed = committed
                            self.st.provisional = provisional
                            self.st.partial = _join(committed, provisional)
                            self.st.lat.append(min((now - utt_t0) * 1000, 2000))
                    elif awaiting_final or utt_t0 is not None:
                        if text:
                            self.st.utts += 1
                            self.st.words += len(text.split())
                            self.st.finals.append((text, self.st.lat[-1]
                                                   if self.st.lat else 0,
                                                   time.strftime("%H:%M:%S")))
                            self.st.n_finals += 1
                        awaiting_final = False
                        self.st.partial = ""
                        utt_t0 = None
                # chip/viz read the turn truth directly: the first partial
                # can lag onset by the whole server round trip, and "LISTENING"
                # while audio is already streaming read as broken.
                self.st.utt_open = utt_t0 is not None
                if self.st.hidden or self.st.paused:
                    # page left or paused: close cleanly so the service frees its
                    # single stream slot; _main parks until shown again
                    if service:
                        try:
                            await asyncio.wait_for(
                                ws.send(json.dumps(
                                    {"type": "session.close"})), timeout=0.5)
                        except Exception:
                            pass
                    self.st.connected = False
                    self.st.utt_open = False
                    return
                # ── send: pace to realtime, but never block on a SLOW ───
                # server. CPU decode runs ~3x realtime; awaiting the send
                # inline let the queue back up while recv starved (the
                # "loaded but not transcribing on CPU" bug — queue sat
                # full, zero partials). send is fire-and-forget on a task
                # so the loop keeps draining + receiving regardless.
                now = time.monotonic()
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
                                    ws.send(end_msg), timeout=0.5)
                                utt_t0 = None
                                awaiting_final = True
                                # Utterance is OVER — wipe the rolling
                                # partial so it doesn't sit frozen above the
                                # RMS bar; the final lands in the log box
                                # below instead (2026-09-12 layout fix).
                                self.st.partial = ""
                            except Exception:
                                pass
                        if service and now - last_keepalive >= 60.0:
                            # PAUSED / MIC DEAD idle path: no chunk is even
                            # dequeued, so the keepalive further down never
                            # fires — the server idle-closed the session at
                            # 120 s and the header flapped LINKING every
                            # ~2 min while paused. Keepalive here too.
                            last_keepalive = now
                            try:
                                await asyncio.wait_for(
                                    ws.send(json.dumps(
                                        {"type": "session.update"})),
                                    timeout=0.5)
                            except asyncio.TimeoutError:
                                pass
                            except Exception:
                                raise  # dead link → reconnect path
                        # Page hidden -> RELEASE the single ASR slot.
                        # ASR_MAX_STREAMS=1: a hidden STT page that keeps
                        # its socket open starves the voice loop (and itself
                        # on re-entry), which is exactly the LINKING /
                        # "retrying / offline" churn. Leaving the `async with`
                        # closes the socket; _main parks while hidden and
                        # reconnects on show.
                        if self.st.hidden:
                            self.st.connected = False
                            return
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
                    just_onset = False
                    if utt_t0 is None:
                        self.st.quiet.append(_rms)
                        if _rms >= _quiet_thr(self.st.quiet):
                            utt_t0 = time.monotonic()
                            last_voice_t = utt_t0
                            just_onset = True
                    elif _rms >= _quiet_thr(self.st.quiet,
                                            warmup_sentinel=False):
                        # voiced chunk while the turn is open — hold it
                        last_voice_t = time.monotonic()
                    if (utt_t0 is not None
                            and time.monotonic() - last_voice_t > 1.2):
                        try:
                            await asyncio.wait_for(ws.send(end_msg),
                                                   timeout=0.5)
                        except Exception:
                            pass
                        utt_t0 = None
                        awaiting_final = True
                        self.st.partial = ""
                        idle_ring.clear()
                    if service and utt_t0 is None:
                        # idle: cache for the onset pre-roll, drop from the
                        # stream, keepalive well inside the 120 s idle close
                        idle_ring.append(pcm)
                        self.st.drop_s += len(pcm) / (2.0 * SAMPLE_RATE)
                        if now - last_keepalive >= 60.0:
                            last_keepalive = now
                            try:
                                await asyncio.wait_for(
                                    ws.send(json.dumps(
                                        {"type": "session.update"})),
                                    timeout=0.5)
                            except asyncio.TimeoutError:
                                pass
                            except Exception:
                                raise  # dead link → reconnect path
                        last_send = now
                        continue
                    try:
                        if service and just_onset:
                            for prev in idle_ring:  # 300 ms onset pre-roll
                                await asyncio.wait_for(
                                    ws.send(prev), timeout=0.5)
                                self.st.sent_s += len(prev) / (
                                    2.0 * SAMPLE_RATE)
                            idle_ring.clear()
                        await asyncio.wait_for(ws.send(pcm), timeout=0.5)
                        self.st.sent_s += len(pcm) / (2.0 * SAMPLE_RATE)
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
            self.st.utt_open = False    # no session → no open turn
            try:
                await rcv
            except asyncio.CancelledError:
                pass          # BaseException: the hide-park path cancels rcv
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
                ("y", "copy_final", "Copy"),
                ("b", "bench", "Independent ASR bench"),
                ("f", "finals_only", "Finals only"),
                ("x", "export", "Export log")]

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._st = _State()
        self._monitor = self._st
        self._captions = CaptionSession(ENGINE.caption_session)
        self._bench_state = _State()
        self._bench = False
        self._seen_finals = set()
        self._cleared_through = 0.0
        self._audio_q: queue.Queue = queue.Queue(maxsize=128)
        self._started = False
        # drain cursors track _State's monotonic n_finals/n_errors —
        # len(deque) pins at maxlen after wrap (old bug: lines stopped)
        self._shown_finals = 0
        self._shown_errors = 0
        self._base_finals = 0
        self._backend: str | None = None
        self._finals_only = False
        self._loop_asr: bool | None = None
        self._stop = threading.Event()

    def compose(self) -> ComposeResult:
        yield SttChips(id="stt-chips")
        with card("Listening", "p pause · c clear · y copy", id="stt-live"):
            yield Scope([], key="cyan", id="stt-scope")
            yield SttCaption(id="stt-caption")
        with card("Finals", "voice-loop speech · no second ASR connection", id="stt-finals"):
            yield SttFinals(id="stt-final-list")

    def on_mount(self) -> None:
        if os.environ.get("TUI4_FROZEN") == "1":
            # golden frame: no threads, no timers, deterministic body
            # the frozen frame carries the same bench numbers the kit
            # ships (the doctor's canned verdicts do the same) — the
            # golden then shows the chips and the finals list, not dashes
            self.query_one("#stt-chips", SttChips).set_rows([
                ("first partial", "1.14 s", "amber"),
                ("last final", "44 ms", "mint"),
                ("preset", "5.6 / 0.16 / 0.40", "text"),
                ("finalizer", "flush", "text"),
                ("utterance", "#12", "text"),
            ])
            self.query_one("#stt-caption", SttCaption).set_caption(
                "Hey Starlight, start Moonlight with the Parakeet model and",
                " check the")
            # the kit's deterministic wave (a flat line says nothing):
            # demo_data.D.wave(320, 9) EXACTLY — the envelope carries
            # the second sine term (0.35 + 0.65·sin(i/n·π)), which is
            # what makes the trace rise AND fall. Ours dropped that term,
            # so the frozen frame showed a ramp with a plateau instead of
            # the reference's wave.
            import math as _math
            import random as _rnd
            _r = _rnd.Random(9)
            _w = []
            for _i in range(320):
                _env = (max(0.0, _math.sin(_i / 320 * _math.pi * 3.2)) ** 1.5
                        * (0.35 + 0.65 * _math.sin(_i / 320 * _math.pi)))
                _w.append(_env * (0.55 + 0.45 * _r.random())
                          * (1 if _i % 2 else -1))
            self.query_one("#stt-scope", Scope).samples = _w
            self.query_one("#stt-final-list", SttFinals).set_rows([
                ("22:54:03", "Is llama.cpp running right now?", 41, "flush"),
                ("22:53:48", "Turn the volume down a little.", 38, "flush"),
                ("22:53:31", "Remind me to call my mother this evening.",
                 52, "flush"),
                ("22:53:12", "What's the weather like tomorrow morning?",
                 44, "flush"),
            ])
            return
        # 5Hz paint only while visible — hidden pages don't re-render
        self._timer = self.set_interval(0.2, self._paint)
        self._timer.pause()

    def on_show(self) -> None:
        if os.environ.get("TUI4_FROZEN") == "1":
            return
        if not self.display:
            return
        # A new F8 visit is a fresh captions session. Cached timeline rows
        # and the previous session's partial must not reappear.
        self._cleared_through = time.time()
        self._seen_finals.clear()
        self._monitor.finals.clear()
        self._monitor.partial = self._monitor.committed = self._monitor.provisional = ""
        self._monitor.lat.clear()
        self._base_finals = self._shown_finals = self._monitor.n_finals
        self._timer.resume()
        self._captions.set_visible(not self._monitor.paused)
        self._paint()

    def on_hide(self) -> None:
        if os.environ.get("TUI4_FROZEN") == "1":
            return
        self._captions.set_visible(False)
        self._bench_state.hidden = True
        self._bench = False
        self._st = self._monitor
        self._timer.pause()

    def on_unmount(self) -> None:
        self._captions.close()
        self._bench_state.hidden = True
        self._stop.set()

    def _probe(self) -> None:
        """Header health line: is ASR up, which device, is the loop feeding it?"""

        def health() -> dict:
            _ws, admin, label, _svc = _effective_asr()
            try:
                with urllib.request.urlopen(admin, timeout=2) as r:
                    h = json.loads(r.read())
                h["_label"] = label
                return h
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
                label = str(h.get("_label", ""))
                if h.get("status") == "ok" or h.get("state") == "ready":
                    if label.startswith("service"):
                        dev = str(h.get("device") or "")
                        self._backend = f"{label} {dev}" if dev else label
                    else:
                        self._backend = ("GPU parakeet" if "parakeet-unified-en"
                                         in str(h.get("model", "")) else "CPU sherpa")
                else:
                    self._backend = None
                self._loop_asr = (stats.get("live_asr") or {}).get("active")
                time.sleep(2)
        threading.Thread(target=loop, daemon=True).start()

    def _final_line(self, text: str, ms: float, at: str) -> Text:
        """RichLog line: HH:MM:SS arrival wall clock · speaker tint · text ·
        per-utt chip (latency + words) — the bench numbers ride the
        utterance row itself. `at` is stamped at drain time, not render
        time: while the page is hidden the paint tick is paused, so
        strftime here would date every backfilled row to re-show. Full
        text, no truncation — RichLog wraps and the export wants it all."""
        line = Text(f"  {at} ", style=theme.DIM)
        m = _SPK_RE.match(text)
        if m:  # diarization tag present → tint the whole line
            hue = _SPEAKERS[int(m.group(1)) % len(_SPEAKERS)]
            line.append(m.group(0).rstrip() + " ", style=hue)
            line.append(text[m.end():], style=hue)
        else:
            line.append(text, style=theme.HEALTHY)
        words = len(text.split())
        line.append(f"  +{ms:.0f}ms · {words}w", style=theme.DIM)
        return line

    def _status_chip(self, s: _State) -> tuple[str, str, str]:
        """(glyph, style, label) for the partial-line state — paused/
        linking/hearing/listening each visually distinct (§R3.4). HEARING
        keys off the open turn, not the partial: onset→first partial is a
        full server round trip, and LISTENING while streaming reads as
        broken."""
        if s.paused:
            return "⏸", theme.WAITING, "PAUSED"
        if not s.connected:
            return "◌", theme.WAITING, "LINKING"
        if s.partial or s.utt_open:
            return "…", theme.ACCENT, "HEARING"
        return "●", theme.HEALTHY, "LISTENING"
    def refresh_theme(self) -> None:
        """Re-paint on the current theme (the caption bakes its hex)."""
        with contextlib.suppress(Exception):
            self._paint()

    def _monitor_tick(self) -> None:
        s = self._monitor
        if s.paused:
            return
        stats = STORE.get("stats") or {}
        lasr = stats.get("live_asr") or {}
        cap = stats.get("capture") or {}
        fresh = STORE.get("core_up") is not False and STORE.age("stats") < 8.0
        link_open = bool(lasr.get("active") or STORE.get("asr_up") is True)
        s.connected = bool(fresh and link_open and not stats.get("mic_muted"))
        s.last_close_reason = ("microphone paused or in use" if stats.get("mic_muted") else
                               "voice engine or ASR unavailable" if not s.connected else "")
        self._backend = str(lasr.get("backend") or stats.get("asr_backend") or "service") + " · voice loop"
        s.utt_open = bool((stats.get("command_buffer") or {}).get("recording")
                          or (lasr.get("active") and lasr.get("partial_count")))
        caption = stats.get("stt_session")
        if (not s.connected or stats.get("mic_muted")
                or (isinstance(caption, dict) and self._captions.state == "active"
                    and not caption.get("caption_turn"))):
            s.utt_open = False
        partial = str(lasr.get("last_partial") or "") if s.utt_open else ""
        s.partial = partial
        s.committed = str(lasr.get("last_committed") or "") if partial else ""
        s.provisional = (str(lasr.get("last_provisional") or "") if partial and
                         "last_provisional" in lasr else partial)
        if cap.get("rms") is not None and s.connected:
            s.ring.append(float(cap["rms"]))
        ms = lasr.get("first_partial_ms")
        if s.utt_open and isinstance(ms,(int,float)) and ms > 0:
            s.lat.clear()
            s.lat.append(ms)
        # ASR results arrive before generation or audio playback finishes.
        # Merge cached rings; a nonempty long timeline may still predate
        # the freshest short /events poll. The key below deduplicates both.
        events = ((STORE.get("timeline") or {}).get("timeline") or []) + ((STORE.get("events") or {}).get("events") or [])
        events = sorted((ev for ev in events if isinstance(ev, dict) and ev.get("event") == "STTFinal"),
                        key=lambda ev: ev.get("timestamp") if isinstance(ev.get("timestamp"), (int, float)) else 0)
        live_keys = {(ev.get("timestamp"),str((ev.get("data") or {}).get("transcript") or "").strip())
                     for ev in events if ev.get("event") == "STTFinal"}
        self._seen_finals.intersection_update(live_keys)
        for ev in events:
            if ev.get("event") != "STTFinal":
                continue
            d = ev.get("data") or {}
            text = str(d.get("transcript") or "").strip()
            ts = float(ev.get("timestamp") or 0)
            if not text or ts <= self._cleared_through:
                continue
            k = (ts,text)
            if k in self._seen_finals:
                continue
            self._seen_finals.add(k)
            ms = d.get("asr_ms")
            s.finals.append((text, float(ms) if isinstance(ms,(int,float)) and ms >= 0 else -1,
                             time.strftime("%H:%M:%S",time.localtime(ts))))
            s.n_finals += 1

    def _paint(self) -> None:
        if not self._bench and os.environ.get("TUI4_FROZEN") != "1":
            self._monitor_tick()
        s = self._st
        # drain new log lines (threads never touch widgets directly).
        # cursors are clamped to the deque window first: while hidden the
        # timer is paused, and >maxlen arrivals would push idx negative.
        try:
            log = self.query_one("#stt-log", RichLog)
        except Exception:
            log = None
        self._shown_errors = max(self._shown_errors,
                                 s.n_errors - len(s.errors))
        self._shown_finals = max(self._shown_finals,
                                 s.n_finals - len(s.finals))
        while self._shown_errors < s.n_errors:
            idx = self._shown_errors - (s.n_errors - len(s.errors))
            e = s.errors[idx]
            self._shown_errors += 1
            if log is not None:
                log.write(Text(f"  ⚠ {e}", style=theme.FAILED))
            cast("StarlightApp", self.app).flash(f"asr: {e}")
        finals = list(s.finals)
        try:
            self.query_one("#stt-final-list", SttFinals).set_rows(
                [(at, text, ms, "bench" if self._bench else "voice") for text, ms, at in reversed(finals)])
        except Exception:
            pass
        # ── kit frame: scope · caption · chips ─────────────────────
        # the scope is the rolling RMS envelope (the engine publishes
        # scalars, not PCM — an honest envelope, not a fake waveform)
        try:
            scope = self.query_one("#stt-scope", Scope)
            scope.samples = list(s.ring)[-160:]
            scope.refresh()
        except Exception:
            pass
        # caption: the committed prefix (never changes) + the tail still
        # being heard (italic) + the caret — ONE utterance, two tones
        try:
            self.query_one("#stt-caption", SttCaption).set_caption(
                s.committed or "", s.provisional or "")
        except Exception:
            pass
        # chips: the bench numbers, measured — "—" when nothing landed
        lat = list(s.lat)
        rows = [
            ("first partial",
             f"{lat[0] / 1000:.2f} s" if lat else "—", "amber"),
            ("last final",
             f"{finals[-1][1]:.0f} ms" if finals and finals[-1][1] >= 0 else "—", "mint"),
            ("source", str(self._backend or "—"), "text"),
            ("mode", "bench" if self._bench else "shared", "text"),
            ("utterance", f"#{max(0, s.n_finals - self._base_finals)}", "text"),
        ]
        try:
            chips = self.query_one("#stt-chips", SttChips)
            chips.rows = rows
            chips.live = bool(s.connected and not s.paused)
            glyph, _, label = self._status_chip(s)
            chips.status = (f"{glyph} {label}", "amber" if s.paused or not s.connected else "cyan")
            self.query_one("#stt-live").border_title = label.title()
            caption_state = self._captions.state
            if s.paused:
                detail = "P resume · no captions while paused"
            elif not self._bench and caption_state in ("linking", "unavailable"):
                detail = ("Opening captions…" if caption_state == "linking"
                          else "Caption session unavailable · showing normal voice turns")
            elif not self._bench and caption_state=="active" and ((STORE.get("stats") or {}).get("stt_session") or {}).get("waiting"):
                detail = "Captions ready for the next turn · current reply finishing"
            elif not s.connected and s.last_close_reason:
                detail = s.last_close_reason[:60]
            else:
                detail = "P pause · B independent bench · Y copy"
            self.query_one("#stt-live").border_subtitle = detail
            self.query_one("#stt-finals").border_subtitle = (
                "bench · not sent to LLM" if self._bench else
                "live captions · not sent to LLM" if caption_state == "active" else
                "normal voice turns · caption lease inactive")
            chips.refresh()
        except Exception:
            pass

    def action_bench(self) -> None:
        if os.environ.get("TUI4_FROZEN") == "1":
            return
        self._bench = not self._bench
        self._st = self._bench_state if self._bench else self._monitor
        self._base_finals = 0
        self._shown_errors = self._st.n_errors
        self._shown_finals = self._st.n_finals
        if self._bench:
            # Wait for explicit release (or TTL) before acquiring the
            # existing bench mic lease, even after rapid F8/B navigation.
            self._captions.set_visible(False, parked=lambda: call_ui(self.app, self._start_bench))
            self.app.flash("parking captions for independent ASR bench")
        else:
            self._bench_state.hidden = True
            self.app._panel_mic("stt", bench=False)
            self._captions.set_visible(not self._monitor.paused)
            self.app.flash("engine live captions")

    def _start_bench(self) -> None:
        if not self.display or not self._bench:
            return
        self._bench_state.hidden = False
        self.app._panel_mic("stt", bench=not self._bench_state.paused)
        if not self._started:
            self._started = True
            MicCapture(self._audio_q, self._bench_state).start()
            ASRClient(self._audio_q, self._bench_state).start()

    def action_pause(self) -> None:
        self._st.paused = not self._st.paused
        if os.environ.get("TUI4_FROZEN") != "1":
            if self._bench:
                if not self._bench_state.hidden:
                    self.app._panel_mic("stt", bench=not self._st.paused)
            else:
                self._cleared_through = time.time()
                self._st.partial = self._st.committed = self._st.provisional = ""
                self._captions.set_visible(not self._st.paused)
        cast("StarlightApp", self.app).flash(
            f"STT {'bench' if self._bench else 'captions'} {'paused' if self._st.paused else 'live'}")

    def action_ab(self) -> None:
        """P5: gpu↔cpu bench swap — F5's asr_device cycle is THE
        service-control path (systemctl --user stop/start of the two
        mutually-exclusive parakeet units); no new endpoint invented.
        Confirm-guarded: first press arms, second within 10s swaps —
        a model load is 90s of downtime, not a toggle to trip over.
        Legacy backend only: the service backend has no cpu variant."""
        app = cast("StarlightApp", self.app)
        if (self._backend or "").startswith("service"):
            app.flash("service backend — gpu/cpu swap is legacy-only; "
                      "F5 ▸ ASR backend switches backends")
            return
        now = time.monotonic()
        if getattr(self, "_arm_t", 0.0) and now - self._arm_t < 10.0:
            self._arm_t = 0.0
            ack = _settings.run("asr_device")
            app.flash(f"asr swap: {ack}")
        else:
            self._arm_t = now
            app.flash("press B again within 10s to swap "
                      "parakeet gpu↔cpu (model reload ~90s)")

    def action_finals_only(self) -> None:
        """`f` — finals only: the scope and the caption step aside so the
        list of what the LLM received has the screen (kit F8).

        The action existed from the start; the BINDING did not — the
        footer promised "f finals only" and the key did nothing.
        """
        self._finals_only = not self._finals_only
        for wid in ("#stt-live",):
            with contextlib.suppress(Exception):
                self.query_one(wid).display = not self._finals_only
        self.app.flash("finals only" if self._finals_only else "live view")

    def action_copy_final(self) -> None:
        """Kit F8 `y`: the last final → clipboard (OSC52, like F2)."""
        finals = list(self._st.finals)
        if not finals:
            cast("StarlightApp", self.app).flash("no final to copy yet")
            return
        cast("StarlightApp", self.app).copy_to_clipboard(finals[-1][0])
        cast("StarlightApp", self.app).flash("final copied")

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
                for text, ms, at in self._st.finals:
                    f.write(f"{at}  +{ms:.0f}ms  "
                            f"{len(text.split())}w  {text}\n")
            app.flash(f"bench log → {path}")
        except OSError as e:
            app.flash(f"export failed: {e}")

    def action_clear(self) -> None:
        s = self._st
        s.lat.clear()
        s.partial = s.committed = s.provisional = ""
        s.utts = s.words = 0
        s.sent_s = s.drop_s = 0.0
        s.t0 = time.monotonic()           # restart the session clock
        s.finals.clear()
        if not self._bench:
            self._cleared_through = time.time()
        s.errors.clear()
        s.ring.clear()
        self._base_finals = s.n_finals
        self._shown_finals = s.n_finals    # cursors = totals (deque may wrap)
        self._shown_errors = s.n_errors
        self._paint()
