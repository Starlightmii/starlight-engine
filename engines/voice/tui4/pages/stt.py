"""F8 reuses the voice loop's caption stream when its lease is confirmed.

P pauses this view and returns speech to the assistant. B starts a separate
recognition bench after the caption session and microphone handoff settle.
Only X writes the displayed finals to an operator log.
"""

from __future__ import annotations

import contextlib

import json
import math
import os
import queue
import subprocess
import threading
import time
from collections import deque

from typing import TYPE_CHECKING, cast

from textual.app import ComposeResult
from textual.widget import Widget

from .. import theme
from ..caption_session import CaptionSession
from ..engine import ENGINE
from ..exports import write_report
from ..power import input_block
from ..store import STORE, route_info, speech_route
from ..kitwidgets import (Scope, SttCaption, SttChips, SttFinals, call_ui, card)
from . import settings as _settings
if TYPE_CHECKING:                      # app owns flash (cast gate)
    from ..app import StarlightApp

WS_URI = "ws://127.0.0.1:8765/ws"
ADMIN = "http://127.0.0.1:8766/health"

def _resolve(a: dict) -> tuple[str, str, str, bool]:
    """(ws_uri, admin_url, label, is_service) from an asr config block."""
    if a.get("backend") == "service":
        http = (a.get("service_http") or "http://127.0.0.1:8780").rstrip("/")
        ws = a.get("service_ws") or "ws://127.0.0.1:8780/v1/asr/stream"
        admin, service = f"{http}/health/ready", True
    else:
        ws = a.get("legacy_ws") or WS_URI
        admin, service = ADMIN, False
    host, loopback, port = route_info(ws)
    label = f":{port}" if loopback and port else host
    return ws, admin, ("service " if service else "legacy ") + label, service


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

def _join(committed: str, provisional: str) -> str:
    """Service partial → display text (committed + trailing hypothesis)."""
    if not provisional:
        return committed
    if not committed:
        return provisional
    return f"{committed} {provisional}"


def _measured_ms(value) -> float:
    """Zero is a real reading. A missing or invalid timing gets an em dash."""
    if type(value) in (int, float) and 0 <= value < math.inf:
        return float(value)
    return -1.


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
        self.route = None
        self.connected = False
        self.paused = False
        self.hidden = True      # F8 not shown: mic + WS session parked
        self.closed = threading.Event()
        self.generation = 0
        self.audio_lock = threading.Lock()
        self.utt_open = False   # energy detector has a turn open (before the
        # first partial lands the chip has no other "hearing" signal)
        self.t0 = time.monotonic()          # session clock origin
        self.lat: deque = deque(maxlen=1)       # first partial of the current utterance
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

    def interrupt(self):
        # A stalled driver may be blocking read(). Wake it immediately;
        # the capture thread owns the final wait and pipe cleanup.
        proc = self.proc
        if proc is not None:
            with contextlib.suppress(OSError):
                proc.terminate()

    def run(self) -> None:
        cmd = ["arecord", "-D", ALSA_DEV, "-f", "S16_LE", "-r",
               str(SAMPLE_RATE), "-c", "1", "-t", "raw", "-q"]
        import numpy as np
        while not self.st.closed.is_set():
            generation = self.st.generation
            if self.st.hidden or self.st.paused:
                self.st.closed.wait(0.2)
                continue
            try:
                self.proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, bufsize=CHUNK_BYTES * 8,
                    preexec_fn=_die_with_parent)
                while (generation == self.st.generation and not self.st.closed.is_set()
                       and not self.st.hidden and not self.st.paused):
                    data = self.proc.stdout.read(CHUNK_BYTES) if self.proc.stdout else b""
                    if (self.st.hidden or self.st.paused or self.st.closed.is_set()
                            or generation != self.st.generation):
                        break
                    if not data:
                        raise RuntimeError("arecord EOF")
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
                    with self.st.audio_lock:
                        if generation != self.st.generation:
                            break
                        with contextlib.suppress(queue.Full):
                            self.q.put_nowait(data)
            except Exception as e:
                if generation == self.st.generation and not self.st.hidden:
                    self.st.errors.append(f"capture: {e}")
                    self.st.n_errors += 1
            finally:
                if self.proc:
                    with contextlib.suppress(OSError):
                        self.proc.terminate()
                    try:
                        self.proc.wait(timeout=.5)
                    except subprocess.TimeoutExpired:
                        self.proc.kill()
                        self.proc.wait()
                    if self.proc.stdout:
                        self.proc.stdout.close()
                    self.proc = None
            if not self.st.hidden and not self.st.paused:
                self.st.closed.wait(1.0)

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
        while not self.st.closed.is_set():
            if self.st.hidden or self.st.paused:  # no idle ASR lease while paused
                await _aio.sleep(0.5)
                continue
            connected_ok = False
            generation = self.st.generation
            t_conn = time.monotonic()
            try:
                # CPU backend can take ~16s to emit the first partial of a
                # long utterance (decode ~3x realtime); a tight 20s client
                # ping timeout aborted the session right as text started
                # flowing — the "CPU loads but never transcribes" bug.
                ws_uri, _admin, label, is_service = _effective_asr()
                if generation != self.st.generation or self.st.hidden or self.st.paused:
                    continue
                self._handshaked = False
                async with websockets.connect(ws_uri, ping_interval=25,
                                              ping_timeout=90,
                                              max_queue=128) as ws:
                    if generation != self.st.generation or self.st.hidden or self.st.paused:
                        continue
                    connected_ok = True
                    self.st.route = label
                    self.st.connected = not is_service
                    self.st.last_close_reason = ""
                    await self._session(ws, is_service)
            except Exception as e:
                if generation != self.st.generation or self.st.hidden or self.st.paused:
                    continue
                self.st.connected = False
                if not self.st.last_close_reason:
                    self.st.errors.append(f"Connection failed · {type(e).__name__}")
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

        generation = self.st.generation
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
                    if (generation != self.st.generation or self.st.hidden or
                            self.st.paused or self.st.closed.is_set()):
                        return
                    try:
                        data = json.loads(msg)
                    except Exception:
                        continue
                    if not isinstance(data, dict):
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
                            timing = data.get("timing")
                            recv_q.put_nowait(("final", data.get("text", ""),
                                               timing if isinstance(timing, dict) else {}))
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
                            self.st.n_errors += 1
                            self.st.last_close_reason = _why
                            self.st.connected = False
                            return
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
                if generation == self.st.generation and not self.st.hidden and not self.st.paused:
                    self.st.last_close_reason = f"ASR disconnected · {type(e).__name__}"
                    self.st.errors.append(self.st.last_close_reason)
                    self.st.n_errors += 1

        rcv = asyncio.create_task(receiver())
        utt_t0: float | None = None
        last_voice_t = 0.0    # last chunk that cleared the quiet floor
        commit_at = None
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
                while (generation == self.st.generation and not self.st.hidden
                       and not self.st.paused and not self.st.closed.is_set()):
                    try:
                        kind, text, *extra = recv_q.get_nowait()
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
                            if self.st.partial and not self.st.lat:
                                self.st.lat.append((now - utt_t0) * 1000)
                    elif commit_at is not None or utt_t0 is not None:
                        # Service frames supply decoder timing. Legacy workers
                        # may only offer an end-marker to reply interval.
                        timing = extra[0] if extra else {}
                        elapsed = _measured_ms(timing.get("commit_to_final_ms"))
                        if elapsed < 0 and commit_at is not None:
                            elapsed = _measured_ms((now - commit_at) * 1000)
                        newer_turn = commit_at is not None and utt_t0 is not None
                        commit_at = None
                        first = _measured_ms(timing.get("first_partial_ms"))
                        if first >= 0 and not newer_turn:
                            self.st.lat.append(first)
                        if text:
                            self.st.utts += 1
                            self.st.words += len(text.split())
                            self.st.finals.append((text, elapsed, time.strftime("%H:%M:%S")))
                            self.st.n_finals += 1
                        if not newer_turn:
                            self.st.partial = self.st.committed = self.st.provisional = ""
                            utt_t0 = None
                # chip/viz read the turn truth directly: the first partial
                # can lag onset by the whole server round trip, and "LISTENING"
                # while audio is already streaming read as broken.
                self.st.utt_open = utt_t0 is not None
                if (self.st.hidden or self.st.paused or self.st.closed.is_set()
                        or generation != self.st.generation):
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
                if rcv.done():
                    raise ConnectionError("ASR receiver closed")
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
                        if utt_t0 is not None and time.monotonic() - last_pcm_t > 1.2:
                            commit_at = time.monotonic()
                            await asyncio.wait_for(ws.send(end_msg), timeout=0.5)
                            utt_t0 = None
                            self.st.partial = self.st.committed = self.st.provisional = ""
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
                            self.st.lat.clear()
                            last_voice_t = utt_t0
                            just_onset = True
                    elif _rms >= _quiet_thr(self.st.quiet,
                                            warmup_sentinel=False):
                        # voiced chunk while the turn is open — hold it
                        last_voice_t = time.monotonic()
                    if (utt_t0 is not None
                            and time.monotonic() - last_voice_t > 1.2):
                        commit_at = time.monotonic()
                        await asyncio.wait_for(ws.send(end_msg), timeout=0.5)
                        utt_t0 = None
                        self.st.partial = self.st.committed = self.st.provisional = ""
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
            self.st.connected = False
            self.st.partial = self.st.committed = self.st.provisional = ""
            try:
                await rcv
            except asyncio.CancelledError:
                pass          # BaseException: the hide-park path cancels rcv
            except Exception:
                pass


class SttPage(Widget):
    can_focus = True
    """Live transcription session. Keys: P pause · C clear."""

    BINDINGS = [("p", "pause", "Pause view"),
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
        self._caption_wanted = False
        self._bench_waiting = False
        self._handoff = 0
        self._capture = None
        self._bench_since = 0.0
        self._blocked = None
        self._seen_finals = set()
        self._cleared_through = 0.0
        self._audio_q: queue.Queue = queue.Queue(maxsize=128)
        self._started = False
        self._shown_errors = 0
        self._base_finals = 0
        self._backend: str | None = None
        self._finals_only = False

    def compose(self) -> ComposeResult:
        yield SttChips(id="stt-chips")
        with card("Listening", "p pause · c clear · y copy", id="stt-live"):
            yield Scope([], key="cyan", id="stt-scope")
            yield SttCaption(id="stt-caption")
        with card("Finals", "voice-loop speech · no second ASR connection", id="stt-finals"):
            yield SttFinals(id="stt-final-list")

    def on_mount(self) -> None:
        if os.environ.get("TUI4_FROZEN") == "1":
            # Snapshot tests seed the same state the live session uses.
            self._paint()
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
        self._monitor.ring.clear()
        self._monitor.partial = self._monitor.committed = self._monitor.provisional = ""
        self._monitor.lat.clear()
        self._monitor.utts = self._monitor.words = 0
        self._monitor.t0 = time.monotonic()
        self._base_finals = self._monitor.n_finals
        self._shown_errors = self._monitor.n_errors
        self._bench_state.finals.clear()
        self._bench_state.lat.clear()
        self._bench_state.route = None
        self._backend = None
        self._timer.resume()
        self._paint()

    def on_hide(self) -> None:
        if os.environ.get("TUI4_FROZEN") == "1":
            return
        self._set_captions(False)
        self._park_bench()
        self._bench = False
        self._st = self._monitor
        self._timer.pause()

    def on_unmount(self) -> None:
        self._captions.close()
        self._park_bench()
        self._bench_state.closed.set()

    def _set_captions(self, want):
        # The 5 Hz paint loop must never wake the lease worker on each tick.
        if self._caption_wanted != want:
            self._caption_wanted = want
            self._captions.set_visible(want)

    def _input_block(self):
        if STORE.get("core_up") is False:
            return "Offline", "F6 · Check the voice service"
        stats = STORE.get("stats")
        if not stats or STORE.sample_age("stats") > 6:
            return "Waiting", "Waiting for fresh microphone status"
        return input_block(stats, bench=self._bench)

    def _park_bench(self):
        self._handoff += 1
        self._bench_waiting = False
        s = self._bench_state
        s.hidden = True
        if self._capture is not None:
            self._capture.interrupt()
        s.connected = s.utt_open = False
        s.committed = s.provisional = s.partial = ""
        s.ring.clear()
        # Audio captured before a pause must not be sent on the next visit.
        with s.audio_lock:
            s.generation += 1
            while True:
                try:
                    self._audio_q.get_nowait()
                except queue.Empty:
                    break

    def _source(self) -> str:
        return (self._bench_state.route if self._bench else self._backend) or "—"

    def _refresh_keys(self) -> None:
        if self.is_mounted and hasattr(self.app, "_refresh_context"):
            self.app._refresh_context()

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
        fresh = STORE.get("core_up") is not False and STORE.sample_age("stats") <= 6
        if not fresh or input_block(stats):
            s.connected = s.utt_open = False
            s.partial = s.committed = s.provisional = ""
            s.ring.clear()
            self._cleared_through = time.time()
            return
        link_open = bool(lasr.get("active") or STORE.get("asr_up") is True)
        s.connected = link_open
        s.last_close_reason = "" if s.connected else "Voice recognition unavailable · F6 diagnostics"
        backend, _ = speech_route(stats)
        self._backend = str(backend or "ASR") + " · voice loop"
        s.utt_open = bool((stats.get("command_buffer") or {}).get("recording")
                          or (lasr.get("active") and lasr.get("partial_count")))
        caption = stats.get("stt_session")
        if (not s.connected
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
        ms = _measured_ms(lasr.get("first_partial_ms"))
        if s.utt_open:
            s.lat.clear()
            if ms >= 0:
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
            stamp = ev.get("timestamp")
            if not isinstance(stamp, (int, float)) or not 0 < stamp < 253402214400:
                continue
            ts = float(stamp)
            if not text or ts <= self._cleared_through:
                continue
            k = (ts,text)
            if k in self._seen_finals:
                continue
            self._seen_finals.add(k)
            ms = d.get("asr_ms")
            s.finals.append((text, _measured_ms(ms),
                             time.strftime("%H:%M:%S",time.localtime(ts))))
            s.n_finals += 1
            s.utts += 1
            s.words += len(text.split())

    def _paint(self) -> None:
        frozen = os.environ.get("TUI4_FROZEN") == "1"
        power = None
        if not frozen:
            if not self.display:
                return
            power = self._input_block()
            if power and self._bench:
                self.action_bench()
            if self._bench:
                self._check_hold()
            else:
                self._set_captions(not power and not self._monitor.paused)
                self._monitor_tick()
            self._blocked = power
        s = self._st
        # A paused or retired worker cannot repaint a later session.
        # Copy the short error ring before indexing across producer updates.
        if s.n_errors > self._shown_errors:
            total, errors = s.n_errors, list(s.errors)
            for error in errors[-(total - self._shown_errors):]:
                self.app.flash(f"ASR · {error}")
            self._shown_errors = total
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
            scope.display = not (power or s.paused)
            scope.samples = list(s.ring)[-160:] if scope.display else []
            scope.refresh()
        except Exception:
            pass
        # caption: the committed prefix (never changes) + the tail still
        # being heard (italic) + the caret — ONE utterance, two tones
        try:
            caption = self.query_one("#stt-caption", SttCaption)
            caption.hint = (power[1] if power else
                            "Paused · P to resume the bench" if s.paused and self._bench else
                            "View paused · P to resume · F1 M to mute the mic" if s.paused else
                            "Waiting for the microphone handoff" if self._bench_waiting else
                            s.last_close_reason if not s.connected else "")
            caption.set_caption(s.committed or "", s.provisional or "")
        except Exception:
            pass
        # chips: the bench numbers, measured — "—" when nothing landed
        lat = list(s.lat)
        rows = [
            ("first partial",
             f"{lat[0] / 1000:.2f} s" if lat else "—", "amber"),
            ("last final",
             f"{finals[-1][1]:.0f} ms" if finals and finals[-1][1] >= 0 else "—", "mint"),
            ("source", self._source(), "text"),
            ("mode", "bench" if self._bench else "shared", "text"),
            ("utterance", f"#{max(0, s.n_finals - self._base_finals)}", "text"),
        ]
        try:
            chips = self.query_one("#stt-chips", SttChips)
            chips.rows = rows
            chips.live = bool(s.connected and not s.paused)
            glyph, _, label = self._status_chip(s)
            if power:
                label = power[0].upper()
                chips.live = False
            elif self._bench_waiting:
                label = "HANDOFF"
                chips.live = False
            chips.status = ((f"○ {label}", "amber") if power or self._bench_waiting else
                            (f"{glyph} {label}", "amber" if s.paused or not s.connected else "cyan"))
            self.query_one("#stt-live").border_title = label.title()
            caption_state = self._captions.state
            session = (STORE.get("stats") or {}).get("stt_session") or {}
            confirmed = (caption_state == "active" and session.get("active") is True
                         and not session.get("waiting"))
            if power:
                detail = "Caption view inactive"
            elif s.paused:
                detail = "Bench stopped" if self._bench else "Voice assistant may still hear you"
            elif not self._bench and caption_state == "active" and session.get("waiting"):
                detail = "Captions ready for the next turn · current reply finishing"
            elif not self._bench and not confirmed:
                detail = ("Caption session unavailable · retrying" if caption_state == "unavailable"
                          else "Checking caption session…")
            elif not s.connected and s.last_close_reason:
                detail = s.last_close_reason[:60]
            else:
                detail = "P pause · B independent bench · Y copy"
            self.query_one("#stt-live").border_subtitle = detail
            self.query_one("#stt-finals").border_subtitle = (
                "Session history" if power or s.paused else
                "bench · not sent to LLM" if self._bench else
                "live captions · not sent to LLM" if confirmed else
                "Unconfirmed · speech may reach the assistant")
            chips.refresh()
        except Exception:
            pass

    def action_bench(self) -> None:
        if os.environ.get("TUI4_FROZEN") == "1":
            return
        power = self._input_block()
        if power and not self._bench:
            self.app.flash(power[1])
            return
        self._bench = not self._bench
        self._st = self._bench_state if self._bench else self._monitor
        self._base_finals = self._st.n_finals - len(self._st.finals)
        self._shown_errors = self._st.n_errors
        if self._bench:
            self._bench_state.paused = False
            self._request_bench()
            self.app.flash("parking captions for independent ASR bench")
        else:
            self._park_bench()
            if getattr(self.app, "_mic_panel", "") == "stt":
                self.app._panel_mic("stt", bench=False)
            self._cleared_through = time.time()
            self.app.flash(power[1] if power else "Returning to shared captions")
        self._refresh_keys()

    def _request_bench(self):
        # Pause/resume must obey exactly the same caption handoff as B.
        self._caption_wanted = False
        self._handoff += 1
        handoff = self._handoff
        self._captions.set_visible(False, parked=lambda: call_ui(self.app, self._start_bench, handoff))

    def _start_bench(self, handoff) -> None:
        if (handoff != self._handoff or not self.display or not self._bench
                or self._bench_state.paused or self._bench_state.closed.is_set()):
            return
        if self._input_block():
            self.action_bench()
            return
        self._bench_since = time.monotonic()
        self._bench_waiting = True
        self.app._panel_mic("stt", bench=True)

    def _check_hold(self) -> None:
        """Never open a second capture before a fresh, confirmed mic handoff."""
        if self._bench_state.paused or (self._bench_state.hidden and not self._bench_waiting):
            return
        live = STORE.current_capture(after=self._bench_since)
        if (not live or live.get("mic_muted") is not True or input_block(live, bench=True)
                or live.get("mic_lease_owner", live.get("mic_muted_owner")) != "tui4:stt"
                or (live.get("stt_session") or {}).get("active")):
            if self._bench_waiting and time.monotonic() - self._bench_since < 6:
                return
            self.action_bench()
            self.app.flash("Bench stopped · microphone handoff unconfirmed")
            return
        if not self._bench_waiting:
            return
        self._bench_waiting = False
        self._bench_state.hidden = False
        if not self._started:
            self._started = True
            self._capture = MicCapture(self._audio_q, self._bench_state)
            self._capture.start()
            ASRClient(self._audio_q, self._bench_state).start()

    def action_pause(self) -> None:
        self._st.paused = not self._st.paused
        if os.environ.get("TUI4_FROZEN") != "1":
            if self._bench:
                if self._st.paused:
                    self._park_bench()
                    if getattr(self.app, "_mic_panel", "") == "stt":
                        self.app._panel_mic("stt", bench=False)
                else:
                    self._request_bench()
            else:
                self._cleared_through = time.time()
                self._st.partial = self._st.committed = self._st.provisional = ""
            self._paint()
        self._refresh_keys()
        block = self._input_block() if not self._st.paused else None
        self.app.flash(block[1] if block else
                       f"STT {'bench' if self._bench else 'captions'} {'paused' if self._st.paused else 'resuming'}")

    def action_finals_only(self) -> None:
        """Toggle the caption and waveform above the session history."""
        self._finals_only = not self._finals_only
        self.query_one("#stt-live").display = not self._finals_only
        self._refresh_keys()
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
        """Append the visible session, preserving unavailable timings."""
        finals = list(self._st.finals)
        if not finals:
            self.app.flash("No transcripts to export")
            return
        mode = "bench" if self._bench else "shared"
        source = " ".join(self._source().split())
        lines = [f"# session {time.strftime('%F %T')} mode={mode} backend={source} utts={len(finals)}"]
        for text, ms, at in finals:
            elapsed = f"{ms:.0f}ms" if ms >= 0 else "—"
            lines.append(f"{at}  {elapsed}  {len(text.split())}w  {' '.join(text.split())}")
        try:
            path = write_report("stt-bench.log", "\n".join(lines) + "\n", append=True)
            self.app.flash(f"Exported {len(finals)} · {path}")
        except OSError as exc:
            self.app.flash(f"Export failed · {exc}")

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
        self._shown_errors = s.n_errors
        self._paint()
