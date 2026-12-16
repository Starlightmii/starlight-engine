"""Service-backed live ASR — same public API as LiveASRStream (live_asr.py).

Speaks the starlight-asr service protocol (WS /v1/asr/stream, D3 contract):
waits for /health/ready, starts a session, streams PCM16 chunks, commits on
finish() and reads transcript.final. Selected with ASR_BACKEND=service.

P1-1 VAD gating (2026-10-16): audio is sent ONLY while the local FireRedVAD
gate is open, with a 300 ms pre-roll ring so no speech is clipped. Silence
never reaches the service, so the GPU does no inference while the user is
quiet (frees it for LLM/TTS). The gate is the same omnivad FireRedVAD used by
the wake path (vad_gate_firered.VADGateFireRed, identical postprocessor
config). End-of-turn stays owned by main.py: finish() sends input.commit at
the pipeline's semantic end-of-speech, and cancel() sends input.clear for
abandoned turns (no speech, quiet-audio skip, TTS echo).
Do not clear captured speech based on the local transport gate's silence:
a short first word may be followed by a natural pause, and no partial yet
does not prove it was noise. The pipeline owns cancellation.
Set ASR_VAD_GATE=0 for the old send-everything behavior — or toggle it live
from the TUI (F5 ▸ LISTENING ▸ ASR VAD gate, POST /config). If omnivad is
not importable the client falls back to passthrough automatically.
"""
import asyncio
import json
import logging
import os
import queue
import threading
import time
import urllib.request

import numpy as np

from live_asr import get_asr_config
from turn_trace import mark as _trace_mark

logger = logging.getLogger("moonlight.live_asr")

READY_WAIT_S = float(os.environ.get("ASR_READY_WAIT_S", "8"))

# P1-1 gating knobs: these shape transport, not turn ownership.
VAD_GATE_ENABLED = os.environ.get("ASR_VAD_GATE", "1").strip().lower() not in (
    "0", "false", "no", "off")
PREROLL_MS = float(os.environ.get("ASR_PREROLL_MS", "300"))
KEEPALIVE_S = 30.0
QUEUE_POLL_S = 0.05

# P1 smart endpoint (on by default; F5 runtime toggle / ASR_SMART_ENDPOINT=0
# can disable): when the live transcript already ends in terminal punctuation
# there is no reason to hold the mic for the incomplete-thought timeout —
# 250 ms of silence is enough. Never below the semantic complete-thought floor
# (200 ms).
SMART_ENDPOINT_ENABLED = os.environ.get("ASR_SMART_ENDPOINT", "1").strip().lower() not in (
    "0", "false", "no", "off")
SMART_ENDPOINT_S = 0.25
SMART_ENDPOINT_MIN_S = 0.20
_TERMINAL_PUNCT = (".", "?", "!", "\u0964")  # includes Hindi danda

# Runtime switches (TUI F5 ▸ LISTENING, POST /config keys asr_vad_gate /
# asr_smart_endpoint): None = follow the env default above. Read per
# gate-init and per silence check, so a toggle lands on the next turn —
# no restart, no env edit.
_RUNTIME: dict = {"vad_gate": None, "smart_endpoint": None}


def _gate_enabled() -> bool:
    v = _RUNTIME["vad_gate"]
    return VAD_GATE_ENABLED if v is None else bool(v)


def _smart_enabled() -> bool:
    v = _RUNTIME["smart_endpoint"]
    return SMART_ENDPOINT_ENABLED if v is None else bool(v)


def get_stream_flags() -> dict:
    """Effective live-ASR switches (engine /config echo + F5 rows)."""
    return {"vad_gate": _gate_enabled(), "smart_endpoint": _smart_enabled()}


def set_stream_flags(vad_gate=None, smart_endpoint=None) -> dict:
    """Set runtime overrides (None = leave unchanged); returns effective."""
    if vad_gate is not None:
        _RUNTIME["vad_gate"] = bool(vad_gate)
    if smart_endpoint is not None:
        _RUNTIME["smart_endpoint"] = bool(smart_endpoint)
    return get_stream_flags()


def smart_endpoint_after(partial: str, fallback: float) -> float:
    """Return the silence-fire threshold for the current live partial.

    Flag off -> fallback unchanged. Flag on (default) and the partial ends in
    terminal punctuation -> 250 ms, clamped to never go below 200 ms and never
    longer than the current threshold.
    """
    if not _smart_enabled():
        return fallback
    text = (partial or "").rstrip()
    if text and text.endswith(_TERMINAL_PUNCT):
        return max(SMART_ENDPOINT_MIN_S, min(SMART_ENDPOINT_S, fallback))
    return fallback

_STOP = object()
_END = object()
_CLEAR = object()
_VOCAB = None


class _Onset:
    """Queued marker: send {"type":"input.onset","offset_ms":...} in order."""
    __slots__ = ("offset_ms",)

    def __init__(self, offset_ms: float):
        self.offset_ms = offset_ms


def _default_vocabulary():
    global _VOCAB
    if _VOCAB is None:
        raw = os.environ.get("ASR_VOCABULARY", "")
        _VOCAB = [v.strip() for v in raw.split(",") if v.strip()] if raw else []
    return list(_VOCAB)


def _join(committed, provisional):
    if not provisional:
        return committed
    if not committed:
        return provisional
    return f"{committed} {provisional}"


def _wait_ready(timeout, config=None):
    base = (config or get_asr_config())["service_http"]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{base}/health/ready", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


class ServiceASRStream:
    """Stream mic audio to the starlight-asr service; return the final transcript."""

    def __init__(self, on_partial=None):
        self.on_partial = on_partial
        self.backend = "service"
        self._next_config = None
        self._session_config = None
        self._send_q = queue.Queue(maxsize=512)
        self._thread = None
        self._lifecycle_lock = threading.RLock()
        self._generation = 0
        # Immutable (generation, processed frames, monotonic observation):
        # telemetry and capture can read progress without blocking on I/O.
        self._server_progress = (0, 0, None)
        self._cancelled = False
        self._loop = None
        self.active = False
        self.last_partial = ""
        self.last_committed = ""
        self.last_provisional = ""
        self._final = None
        self._final_ready = threading.Event()
        self._connected = threading.Event()
        self._connect_failed = threading.Event()
        self.partial_count = 0
        self.started_t = None
        self.first_partial_t = None
        self.last_final = ""
        self.last_final_latency_s = None
        self.finish_latency_s = None
        # P1-1 VAD gating state
        self._gate = None              # VADGateFireRed or None (passthrough)
        self._gate_mode = "uninit"     # vad | passthrough | disabled
        self._capture_owned = False
        self._preroll_samples = int(PREROLL_MS * 16)
        self._ring = np.zeros(0, dtype=np.int16)
        self._gate_open = False
        self._gate_closed_s = 0.0
        self._speech_s = 0.0           # gated speech in current utterance
        self._abs_samples = 0
        self._last_sent_abs = 0          # samples fed to VAD since start()
        self._server_utt_open = False  # audio sent, not yet cleared/committed
        self._first_report_sent = False
        self._sent_ms = 0.0
        self._suppressed_ms = 0.0
        self._gate_open_events = 0
        self._short_speech_clears = 0
        self._onset_offsets_ms = []

    def prepare(self):
        """Load the streaming gate before the capture thread accepts speech."""
        self._ensure_gate()

    def _ensure_gate(self):
        want = _gate_enabled()
        if self._gate_mode != "uninit":
            # One gate instance is reused across turns (model load is
            # expensive), so only rebuild when the F5 runtime switch flipped
            # the wanted mode; otherwise the cached gate stands.
            if (self._gate_mode == "disabled") == (not want):
                return
        if not want:
            self._gate = None
            self._gate_mode = "disabled"
            return
        try:
            from vad_gate_firered import VADGateFireRed
            gate = VADGateFireRed()
            if getattr(gate, "_vad", None) is None:
                logger.warning("[LIVE_ASR] omnivad backend unavailable — "
                               "VAD gating disabled (passthrough)")
                self._gate_mode = "passthrough"
                return
            self._gate = gate
            self._gate_mode = "vad"
            logger.info("[LIVE_ASR] VAD gating on: %s pre-roll %.0fms", self._gate_mode, PREROLL_MS)
        except Exception as e:
            logger.warning("[LIVE_ASR] VAD gate init failed (%s) — passthrough", e)
            self._gate_mode = "passthrough"

    def stop(self, timeout: float = 4.0) -> bool:
        """Close the service WebSocket and RELEASE the single server slot.

        Root cause (2026-10-18, "LIVE STT shows :8780 retrying / offline"):
        ASR_MAX_STREAMS=1 allows exactly one stream. ServiceASRStream had a
        start() but NO stop(), so the socket opened on the first utterance and
        was never closed. The STT page takes the microphone via mic_muted,
        which muted *processing* but left this socket holding the only slot --
        so every STT connect was rejected "busy" and retried forever, showing
        LINKING / "retrying / offline" while the local waveform kept animating
        (that waveform is local capture and never proved transmission).

        Returns True when the worker thread exited.
        """
        with self._lifecycle_lock:
            self.active = False
            generation = self._generation
            thread = self._thread
            try:
                self._send_q.put_nowait(_STOP)
            except queue.Full:
                pass
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        alive = bool(thread is not None and thread.is_alive())
        with self._lifecycle_lock:
            if generation == self._generation:
                self._connected.clear()
        if alive:
            logger.warning("[LIVE_ASR] worker did not exit within %.1fs", timeout)
        return not alive

    def start(self):
        with self._lifecycle_lock:
            if self.active:
                # Stale-active recovery (2026-10-18): a worker that died on a
                # failed connect used to leave active=True forever, so start()
                # early-returned for every later utterance — no partials ever
                # came back and the TUI sat on TRANSCRIBING. If the worker is
                # gone, reset and open a fresh stream.
                t = getattr(self, "_thread", None)
                if t is not None and t.is_alive():
                    return True
                logger.warning("[LIVE_ASR] stale active stream (worker dead) — resetting")
                try:
                    self.stop(timeout=0.2)
                except Exception:  # noqa: BLE001
                    self.active = False
            # A prior generation must not consume a new generation's queue.
            old = self._thread
            if old is not None and old.is_alive():
                old.join(timeout=0.25)
                if old.is_alive():
                    logger.warning("[LIVE_ASR] previous stream still closing; use batch fallback")
                    return False
            self._capture_owned = False
            self._session_config = dict(self._next_config or get_asr_config())
            self._next_config = None
            self._generation += 1
            self._server_progress = (self._generation, 0, None)
            self._cancelled = False
            self.active = True
            self._final = None
            self._final_ready = threading.Event()
            self._connected.clear()
            self._connect_failed.clear()
            self.last_partial = ""
            self.last_committed = ""
            self.last_provisional = ""
            self.last_final = ""
            self.partial_count = 0
            self.started_t = time.time()
            self.first_partial_t = None
            self.finish_latency_s = None
            self.last_final_latency_s = None
            self._ensure_gate()
            if self._gate is not None:
                try:
                    self._gate.reset()
                except Exception:
                    pass
            self._ring = np.zeros(0, dtype=np.int16)
            self._gate_open = False
            self._gate_closed_s = 0.0
            self._abs_samples = 0
            self._last_sent_abs = 0
            self._server_utt_open = False
            self._first_report_sent = False
            self._sent_ms = 0.0
            self._suppressed_ms = 0.0
            self._gate_open_events = 0
            self._short_speech_clears = 0
            self._onset_offsets_ms = []
            while not self._send_q.empty():
                try:
                    self._send_q.get_nowait()
                except queue.Empty:
                    break
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
            # Never block the microphone capture thread waiting for a socket.
            # Incoming audio is queued during the handshake.
            return True

    def accept_confirmed_capture(self):
        """Use the capture owner's VAD decision; never discard its PCM twice."""
        with self._lifecycle_lock:
            if not self.active or self._sent_ms or self._abs_samples:
                return False
            self._capture_owned=True
            return True

    def send_chunk(self, chunk: np.ndarray):
        with self._lifecycle_lock:
            if not self.active:
                return
            try:
                if self._capture_owned or self._gate is None:
                    # The capture owner has already admitted the utterance;
                    # preserve its pre-roll, quiet syllables and right context.
                    raw = chunk.astype(np.int16).tobytes()
                    if raw:
                        self._send_q.put_nowait(raw)
                        self._server_utt_open = True
                        self._sent_ms += len(raw) / 32.0
                    return
                self._send_chunk_gated(chunk)
            except queue.Full:
                # A partial with missing audio must not be treated as a final.
                self._connect_failed.set()
                self._final_ready.set()
                self.active=False
                logger.warning("[LIVE_ASR] send queue overflow; full-buffer retry required")
            except Exception as e:
                logger.warning("[LIVE_ASR] send_chunk error: %s", e)

    def _send_chunk_gated(self, chunk: np.ndarray):
        x = np.asarray(chunk, dtype=np.int16).ravel()
        if x.size == 0:
            return
        self._ring = np.concatenate([self._ring, x])
        if self._ring.size > self._preroll_samples:
            self._ring = self._ring[-self._preroll_samples:]
        res = self._gate.process_chunk(x.astype(np.float32) / 32768.0)
        speech = bool(res.get("is_speech")) and not res.get("init")
        dt_ms = x.size / 16.0
        self._abs_samples += x.size

        was_open = self._gate_open
        if speech:
            self._gate_open = True
            self._gate_closed_s = 0.0
            if not was_open:
                self._gate_open_events += 1
                if not self._server_utt_open:
                    self._server_utt_open = True
                    self._first_report_sent = False
                # Send only unsent pre-roll, not repeated samples from a
                # previous speech burst. Preserve the short pause naturally.
                onset_abs=max(0,self._abs_samples-x.size)
                ring_start_abs=self._abs_samples-self._ring.size
                start=max(ring_start_abs,self._last_sent_abs)
                if not self._first_report_sent:
                    offset_ms=max(0.0,(onset_abs-start)*1000.0/16000.0)
                    self._send_q.put_nowait(_Onset(offset_ms))
                    self._first_report_sent=True
                    self._onset_offsets_ms.append(round(offset_ms,1))
                pcm=self._ring[start-ring_start_abs:]
                if pcm.size:
                    self._send_q.put_nowait(pcm.tobytes())
                    self._sent_ms+=pcm.size/16.0
                    self._last_sent_abs=self._abs_samples
            else:
                self._send_q.put_nowait(x.tobytes())
                self._sent_ms+=dt_ms
                self._last_sent_abs=self._abs_samples
            _trace_mark("last_voiced_sample")
        else:
            if was_open:
                self._gate_open = False
            self._gate_closed_s += dt_ms / 1000.0
            # ASR needs right-context samples at the end of a spoken phrase.
            # Forward a bounded natural silence tail, then suppress idle audio.
            if self._server_utt_open and self._gate_closed_s <= .32:
                self._send_q.put_nowait(x.tobytes())
                self._sent_ms+=dt_ms
                self._last_sent_abs=self._abs_samples
            else:
                self._suppressed_ms += dt_ms
            # Keep the server utterance open until the capture owner commits
            # or cancels it. Silence at this gate is not a turn boundary.

    def finish(self, timeout: float = 8.0) -> str:
        """Return only this generation's uncancelled authoritative final."""
        with self._lifecycle_lock:
            generation = self._generation
            if self._cancelled:
                return ""
            if not self.active:
                # A server auto-final remains valid after its worker exits.
                if self._final is not None:
                    self.last_final = self._final
                    return self._final
                return ""
            t_finish = time.time()
            completed = self._final_ready
            if self._server_utt_open:
                _trace_mark("input_commit")
                try:
                    self._send_q.put_nowait(_END)
                except queue.Full:
                    self._connect_failed.set()
                    completed.set()
            else:
                # No server utterance exists to commit; retry the full buffer.
                self.active = False
                self.last_final = ""
                try:
                    self._send_q.put_nowait(_STOP)
                except queue.Full:
                    pass
                return ""
        got = completed.wait(timeout=timeout)
        with self._lifecycle_lock:
            # A delayed finish caller cannot close or rewrite the next capture.
            if generation != self._generation or self._cancelled:
                return ""
            self.active = False
            self.finish_latency_s = round(time.time() - t_finish, 3)
            try:
                self._send_q.put_nowait(_STOP)
            except queue.Full:
                pass
            if got and self._final is not None and not self._connect_failed.is_set():
                if self.started_t is not None:
                    self.last_final_latency_s = round(time.time() - self.started_t, 3)
                self.last_final = self._final
                return self._final
            self.last_final = ""
            self._connect_failed.set()
            return ""

    def cancel(self):
        """Abandon this capture and immediately release its final waiter."""
        with self._lifecycle_lock:
            self._cancelled = True
            self.active = False
            self._server_utt_open = False
            self._connected.clear()
            for item in (_CLEAR, _STOP):
                try:
                    self._send_q.put_nowait(item)
                except queue.Full:
                    pass
            self._final_ready.set()

    def _record_server_progress(self, processed_frames, generation):
        """Only a fresh decoder acknowledgement can renew stream liveness."""
        if type(processed_frames) is not int or processed_frames <= 0:
            return False
        with self._lifecycle_lock:
            previous_generation, previous_frames, _ = self._server_progress
            if (generation != self._generation or generation != previous_generation
                    or not self.active or self._cancelled
                    or self._connect_failed.is_set()
                    or processed_frames <= previous_frames):
                return False
            self._server_progress = (generation, processed_frames, time.monotonic())
            return True

    def has_recent_progress(self, max_age_s=5.0):
        """Decoder progress is distinct from whether it recognized any words."""
        generation, frames, observed = self._server_progress
        return (generation == self._generation and self.active and not self._cancelled
                and not self._connect_failed.is_set() and frames > 0
                and observed is not None
                and 0 <= time.monotonic() - observed <= max_age_s)

    def stats(self) -> dict:
        generation, processed_frames, progress_at = self._server_progress
        progress_age_ms = (round(max(0.0, time.monotonic() - progress_at) * 1000)
                           if self.active and not self._cancelled
                           and generation == self._generation and progress_at is not None else None)
        first_partial_ms = None
        if self.started_t and self.first_partial_t:
            first_partial_ms = round((self.first_partial_t - self.started_t) * 1000)
        return {
            "active": self.active,
            "connected": self._connected.is_set(),
            "partial_count": self.partial_count,
            "processed_frames": processed_frames if generation == self._generation else 0,
            "progress_age_ms": progress_age_ms,
            "last_partial": self.last_partial[:4096],
            "last_committed": self.last_committed[:4096],
            "last_provisional": self.last_provisional[:4096],
            "last_final": self.last_final[:4096],
            "stream_started_at": self.started_t,
            "first_partial_ms": first_partial_ms,
            "finish_latency_ms": (round(self.finish_latency_s * 1000)
                                  if self.finish_latency_s is not None else None),
            "stream_total_ms": (round(self.last_final_latency_s * 1000)
                                if self.last_final_latency_s is not None else None),
            "backend": "service",
            "active_stream_backend": self.backend if self.active else None,
            "endpoint": (self._session_config or get_asr_config())["service_ws"],
            "vad_gate": "capture" if self._capture_owned else self._gate_mode,
            "gate_open_events": self._gate_open_events,
            "sent_ms": round(self._sent_ms),
            "suppressed_ms": round(self._suppressed_ms),
            "short_speech_clears": self._short_speech_clears,
            "onset_offsets_ms": self._onset_offsets_ms[-4:],
        }

    def _run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._stream())
        except Exception as e:
            logger.warning(f"[LIVE_ASR] service worker error: {e}")
            self._connect_failed.set()
            self._final_ready.set()
        finally:
            try:
                self._loop.close()
            except Exception:
                pass
            # Worker died without a finish()/cancel() (failed connect, error):
            # release the slot so the next start() opens a fresh stream
            # instead of early-returning on a zombie (2026-10-18).
            self._connected.clear()
            self.active = False
            self._final_ready.set()
            if self._connect_failed.is_set():
                logger.warning("[LIVE_ASR] stream worker exited after failure — slot released")

    async def _stream(self):
        import websockets
        config = dict(self._session_config or get_asr_config())
        if not _wait_ready(READY_WAIT_S, config=config):
            logger.warning("[LIVE_ASR] service not ready after %.0fs, connecting anyway", READY_WAIT_S)
        if not self.active:
            return
        try:
            ws_url = config["service_ws"]
            vocabulary = _default_vocabulary()
            async with websockets.connect(
                ws_url, max_size=10_000_000, open_timeout=5, close_timeout=1
            ) as ws:
                await ws.send(json.dumps({
                    "type": "session.start",
                    "audio": {"encoding": "pcm_s16le", "sample_rate": 16000, "channels": 1},
                    "vocabulary": vocabulary,
                    "client": "starlight-main",
                }))
                recv_task = asyncio.create_task(self._recv_loop(ws))
                last_activity = time.monotonic()
                try:
                    while True:
                        if not self.active:
                            break
                        if recv_task.done():
                            await recv_task
                            break
                        if self._connect_failed.is_set():
                            break
                        try:
                            item = await asyncio.to_thread(self._send_q.get, True, QUEUE_POLL_S)
                        except queue.Empty:
                            if not self.active:
                                break
                            # Server idle time is based on application messages,
                            # not WebSocket ping/pong. Preserve vocabulary.
                            if time.monotonic() - last_activity >= KEEPALIVE_S:
                                await ws.send(json.dumps({"type":"session.update","vocabulary":vocabulary}))
                                last_activity = time.monotonic()
                            continue
                        if item is _STOP or not self.active:
                            break
                        if item is _END:
                            await ws.send(json.dumps({"type":"input.commit"}))
                        elif item is _CLEAR:
                            await ws.send(json.dumps({"type":"input.clear"}))
                        elif isinstance(item, _Onset):
                            await ws.send(json.dumps({"type":"input.onset","offset_ms":round(item.offset_ms,1)}))
                        else:
                            await ws.send(item)
                        last_activity = time.monotonic()
                finally:
                    if not recv_task.done():
                        recv_task.cancel()
                    await asyncio.gather(recv_task, return_exceptions=True)
                    try:
                        await ws.send(json.dumps({"type":"session.close"}))
                    except Exception:
                        pass
        except Exception as e:
            logger.warning("[LIVE_ASR] service connection failed: %s", e)
            self._connect_failed.set()
            self._final_ready.set()

    async def _recv_loop(self, ws):
        generation = self._generation
        try:
            while True:
                msg = await ws.recv()
                if self._cancelled or generation != self._generation:
                    return
                try:
                    d = json.loads(msg)
                except Exception:
                    continue
                mtype = d.get("type")
                if mtype == "session.created":
                    self._connected.set()
                elif mtype == "session.closed":
                    logger.info("[LIVE_ASR] session closed: %s", d.get("reason"))
                    if self._final is None:
                        self._connect_failed.set()
                        self._final_ready.set()
                    return
                elif mtype == "ack":
                    if int(d.get("dropped_frames") or 0) > 0:
                        logger.warning("[LIVE_ASR] server dropped audio; full-buffer retry")
                        self._connect_failed.set()
                        self._final_ready.set()
                        return
                    self._record_server_progress(d.get("processed_frames"), generation)
                elif mtype == "transcript.partial":
                    self.last_committed = str(d.get("committed") or "")
                    self.last_provisional = str(d.get("provisional") or "")
                    text = _join(self.last_committed, self.last_provisional)
                    if text and text != self.last_partial:
                        self.last_partial = text
                        self.partial_count += 1
                        if self.first_partial_t is None:
                            self.first_partial_t = time.time()
                        if self.on_partial:
                            try:
                                self.on_partial(text)
                            except Exception:
                                pass
                elif mtype == "transcript.final":
                    _trace_mark("transcript_final")
                    reason=d.get("reason") or d.get("finish_reason")
                    if reason in ("backlog","backlog_overflow"):
                        self._connect_failed.set()
                    else:
                        self._final=d.get("text","")
                    self._final_ready.set()
                    return
                elif mtype == "error" and (not d.get("retryable",False) or d.get("code") in ("backlog_overflow","timeout","cuda_error")):
                    logger.warning("[LIVE_ASR] service not_ready: %s", d.get("message"))
                    self._connect_failed.set()
                    self._final_ready.set()
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[LIVE_ASR] receive ended: %s", exc)
            self._connect_failed.set()
            self._final_ready.set()
