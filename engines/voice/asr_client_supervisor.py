"""Single-owner, generation-tagged ASR WebSocket client (the STT page / voice-loop side of :8780).

Adapted from the reference module
(starlight-improvements/examples/asr_client_supervisor.py); protocol speaks
this repo's starlight-asr contract (session.start, input.commit/clear/onset,
transcript.partial/final, session.closed, error, ack).

Guarantees
  * Exactly ONE supervisor task per client: start() is idempotent (no await between check and create).
  * Every connection gets a generation number; transcripts from an older generation are dropped,
    so a dying socket can never overwrite the state of the current one.
  * A reader task ALWAYS drains incoming messages. If nobody reads, websockets stops reading the
    socket once 16 frames are queued -> Pings are not answered -> the SERVER closes with
    1011 "keepalive ping timeout".
  * Audio from the capture thread enters the loop through call_soon_threadsafe. asyncio.Queue is
    not thread-safe; put_nowait() from another thread may not wake the sender.
  * Bounded queue, drop-oldest, and DISTINCT counters: captured / enqueued / sent / dropped /
    acknowledged-by-server are different facts and are reported separately.
  * The UI renders ONE immutable snapshot, so "mic capturing" and "ASR online" cannot be confused.
  * Close reasons are recorded with direction ("server closed 1011 keepalive ping timeout").

Requires websockets >= 13 and Python >= 3.11.

Probe mode (does not open the microphone -- streams a WAV or a synthetic tone):
    python asr_client_supervisor.py --seconds 30
    python asr_client_supervisor.py --wav hello_16k_mono.wav --commit
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import enum
import json
import logging
import math
import random
import struct
import threading
import time
import wave
from dataclasses import dataclass, replace
from typing import Callable, Iterator

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidURI

log = logging.getLogger("starlight.asr_client")

DEFAULT_URI = "ws://127.0.0.1:8780/v1/asr/stream"
COMMIT = json.dumps({"type": "input.commit"})
CLEAR = json.dumps({"type": "input.clear"})
SESSION_START = json.dumps({
    "type": "session.start",
    "audio": {"encoding": "pcm_s16le", "sample_rate": 16000, "channels": 1},
    "client": "starlight-asr-client",
})
TranscriptCallback = Callable[[int, str, str], None]  # (generation, "partial" | "final", text)
EventCallback = Callable[[int, dict], None]  # (generation, raw server event)


class LinkState(str, enum.Enum):
    IDLE = "idle"
    CONNECTING = "linking"
    ONLINE = "online"
    BACKOFF = "retrying"
    STOPPED = "stopped"


@dataclass
class Counters:
    captured: int = 0             # frames handed over by the capture thread (written ONLY by that thread)
    enqueued: int = 0             # frames accepted into the send queue
    dropped_offline: int = 0      # captured while the link was not ONLINE
    dropped_queue_full: int = 0   # evicted because the sender could not keep up
    dropped_stale: int = 0        # left over from a previous connection, discarded on reconnect
    send_failed: int = 0          # taken from the queue, but the socket died during send
    sent: int = 0
    sent_bytes: int = 0
    server_rx_frames: int = 0     # from server acks: proof that audio ARRIVED
    server_processed_frames: int = 0
    server_dropped_frames: int = 0  # server-side drop-oldest (queue overflow there)
    partials: int = 0
    finals: int = 0
    stale_events_dropped: int = 0
    connects: int = 0


@dataclass(frozen=True)
class LinkSnapshot:
    state: LinkState
    generation: int
    state_age_s: float
    last_close: str | None
    latency_ms: float | None
    last_send_age_s: float | None
    last_server_msg_age_s: float | None
    queue_depth: int
    counters: Counters

    @property
    def flowing(self) -> bool:
        """Online AND the server spoke recently. 'Connected' is not the same as 'working'."""
        return (
            self.state is LinkState.ONLINE
            and self.last_server_msg_age_s is not None
            and self.last_server_msg_age_s < 3.0
        )


def _fmt(who: str, code: int, reason: str) -> str:
    return f"{who} {int(code)}" + (f" {reason}" if reason else "")


def describe_close_exc(exc: BaseException) -> str:
    """Turn an exception into 'who closed, code, reason'. ConnectionClosed carries both frames."""
    if isinstance(exc, ConnectionClosed):
        rcvd, sent = exc.rcvd, exc.sent
        if rcvd is not None and (sent is None or exc.rcvd_then_sent):
            return _fmt("server closed", rcvd.code, rcvd.reason)
        if sent is not None:
            return _fmt("client closed", sent.code, sent.reason)
        return "connection lost (no close frame)"
    return f"{type(exc).__name__}: {exc}"


def describe_ws_close(ws: ClientConnection | None) -> str:
    if ws is None:
        return "closed before handshake"
    p = ws.protocol
    rcvd, sent = p.close_rcvd, p.close_sent
    if rcvd is not None and (sent is None or p.close_rcvd_then_sent):
        return _fmt("server closed", rcvd.code, rcvd.reason)
    if sent is not None:
        return _fmt("client closed", sent.code, sent.reason)
    return "connection lost (no close frame)"


class AsrStreamClient:
    def __init__(
        self,
        uri: str = DEFAULT_URI,
        on_transcript: TranscriptCallback | None = None,
        *,
        session_start: str | None = SESSION_START,
        on_event: EventCallback | None = None,
        queue_frames: int = 50,
        ping_interval: float | None = 20.0,
        ping_timeout: float | None = 60.0,
        open_timeout: float = 5.0,
        backoff_initial: float = 0.5,
        backoff_max: float = 10.0,
        on_state: Callable[[LinkSnapshot], None] | None = None,
    ) -> None:
        self.uri = uri
        self.on_transcript = on_transcript  # must be fast; in a TUI post a message, don't render here
        self.session_start = session_start  # JSON sent before ONLINE (None = legacy, bare WS)
        self.on_event = on_event            # session.created/closed/error, with generation
        self.on_state = on_state
        self.queue_frames = queue_frames
        self.ping_interval = ping_interval
        self.ping_timeout = ping_timeout
        self.open_timeout = open_timeout
        self.backoff_initial = backoff_initial
        self.backoff_max = backoff_max
        self.counters = Counters()
        self._state = LinkState.IDLE
        self._state_since = time.monotonic()
        self._gen = 0
        self._last_close: str | None = None
        self._last_send: float | None = None
        self._last_server_msg: float | None = None
        self._latency_ms: float | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[bytes | str] | None = None
        self._supervisor: asyncio.Task | None = None
        self._ws: ClientConnection | None = None
        self._stopping = False

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> asyncio.Task:
        """Idempotent. Call on the event loop that will own the connection."""
        if self._supervisor is not None and not self._supervisor.done():
            return self._supervisor
        self._stopping = False
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(maxsize=self.queue_frames)
        self._supervisor = self._loop.create_task(self._supervise(), name="asr-link-supervisor")
        return self._supervisor

    async def stop(self) -> None:
        """Clean shutdown: close with 1000 so the server log shows an intentional close.
        (Cancelling a connected task instead makes websockets close with 1011, and every page
        navigation would then look like the keepalive failure in the logs.)"""
        self._stopping = True
        task, self._supervisor = self._supervisor, None
        ws = self._ws
        if ws is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(ws.close(1000, "client stop"), timeout=3)
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._set_state(LinkState.STOPPED)

    # ------------------------------------------------------------------ audio in
    def submit_frame_threadsafe(self, pcm16: bytes) -> None:
        """Call from the audio callback thread. Never blocks; never touches asyncio objects directly."""
        self.counters.captured += 1
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._put, pcm16)
        except RuntimeError:  # loop closed between the check and the call
            pass

    def request_commit(self) -> bool:
        """End of utterance (e.g. from client-side VAD). Ordered after the audio already queued."""
        if self._state is not LinkState.ONLINE:
            return False
        self._put(COMMIT, count=False)
        return True

    def request_clear(self) -> bool:
        """Drop the server-side utterance (barge-in / restart)."""
        if self._state is not LinkState.ONLINE:
            return False
        self._put(CLEAR, count=False)
        return True

    def request_onset(self, offset_ms: float) -> bool:
        """Tell the server when speech actually started (metric anchor)."""
        if self._state is not LinkState.ONLINE:
            return False
        self._put(json.dumps({"type": "input.onset", "offset_ms": round(offset_ms, 1)}),
                  count=False)
        return True

    def _put(self, item: bytes | str, count: bool = True) -> None:  # runs on the loop thread
        assert self._queue is not None
        if self._state is not LinkState.ONLINE:
            if count:
                self.counters.dropped_offline += 1  # honest: audio captured while the link is down is lost
            return
        if self._queue.full():
            self._queue.get_nowait()
            self.counters.dropped_queue_full += 1
        self._queue.put_nowait(item)
        if count:
            self.counters.enqueued += 1

    # ------------------------------------------------------------------ connection management
    async def _supervise(self) -> None:
        attempt = 0
        while True:
            self._gen += 1
            gen = self._gen
            self._set_state(LinkState.CONNECTING)
            ws_ref: ClientConnection | None = None
            try:
                async with connect(
                    self.uri,
                    open_timeout=self.open_timeout,
                    ping_interval=self.ping_interval,
                    ping_timeout=self.ping_timeout,
                    close_timeout=2,
                    max_queue=64,
                ) as ws:
                    if self.session_start is not None:
                        await ws.send(self.session_start)  # starlight-asr: MUST be first
                    ws_ref = self._ws = ws
                    self.counters.connects += 1
                    attempt = 0
                    self._flush_stale()
                    self._set_state(LinkState.ONLINE)
                    log.info("asr link gen=%d online", gen)
                    await self._run_connection(ws, gen)
                close_text = describe_ws_close(ws_ref)
            except asyncio.CancelledError:
                self._ws = None
                raise
            except InvalidURI:
                self._set_state(LinkState.STOPPED)
                raise  # configuration error: retrying will not fix it
            except Exception as exc:  # noqa: BLE001 - the supervisor must survive anything
                close_text = describe_close_exc(exc)
                if not isinstance(exc, (OSError, TimeoutError, ConnectionClosed)):
                    log.exception("asr link gen=%d failed unexpectedly", gen)
            self._ws = None
            self._last_close = close_text
            if self._stopping:
                return
            attempt += 1
            delay = min(self.backoff_max, self.backoff_initial * 2 ** min(attempt - 1, 8))
            delay *= random.uniform(0.5, 1.0)  # jitter: no lock-step reconnect storms
            self._set_state(LinkState.BACKOFF)
            log.warning("asr link gen=%d down (%s); retry #%d in %.1fs", gen, close_text, attempt, delay)
            await asyncio.sleep(delay)

    async def _run_connection(self, ws: ClientConnection, gen: int) -> None:
        reader = asyncio.create_task(self._reader(ws, gen), name=f"asr-reader-g{gen}")
        sender = asyncio.create_task(self._sender(ws), name=f"asr-sender-g{gen}")
        try:
            done, _ = await asyncio.wait({reader, sender}, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if not task.cancelled() and task.exception() is not None:
                    raise task.exception()  # type: ignore[misc]
        finally:
            for task in (reader, sender):
                task.cancel()
            await asyncio.gather(reader, sender, return_exceptions=True)

    async def _reader(self, ws: ClientConnection, gen: int) -> None:
        async for raw in ws:  # always draining -> ping/pong/close keep flowing even when the UI is busy
            self._last_server_msg = time.monotonic()
            if ws.latency:
                self._latency_ms = ws.latency * 1000.0
            if isinstance(raw, bytes):
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                log.warning("asr gen=%d: non-JSON text frame ignored", gen)
                continue
            if not isinstance(msg, dict):
                continue
            kind = msg.get("type")
            if kind == "ack":
                self.counters.server_rx_frames = int(msg.get("rx_frames", 0))
                self.counters.server_processed_frames = int(msg.get("processed_frames", 0))
                self.counters.server_dropped_frames = int(msg.get("dropped_frames", 0))
            elif kind == "transcript.partial":
                text = _join(msg.get("committed", ""), msg.get("provisional", ""))
                self._emit(gen, "partial", text)
            elif kind == "transcript.final":
                self._emit(gen, "final", str(msg.get("text", "")))
            elif kind == "error":
                log.error("asr server error gen=%d: %s", gen, msg.get("message") or msg.get("code"))
                self._event(gen, msg)
            elif kind in ("session.created", "session.closed", "utterance.started",
                          "utterance.cancelled"):
                self._event(gen, msg)

    async def _sender(self, ws: ClientConnection) -> None:
        assert self._queue is not None
        while True:
            item = await self._queue.get()
            try:
                await ws.send(item)
            except ConnectionClosed:
                if isinstance(item, bytes):
                    self.counters.send_failed += 1
                raise
            if isinstance(item, bytes):
                self.counters.sent += 1
                self.counters.sent_bytes += len(item)
                self._last_send = time.monotonic()

    def _flush_stale(self) -> None:
        """Audio (and only audio: never commit/clear) left over from the previous
        connection would land in the NEW utterance; discard it and count it."""
        assert self._queue is not None
        while not self._queue.empty():
            if isinstance(self._queue.get_nowait(), bytes):
                self.counters.dropped_stale += 1

    def _emit(self, gen: int, kind: str, text: str) -> None:
        if gen != self._gen:  # late event from a connection that is already gone
            self.counters.stale_events_dropped += 1
            return
        if kind == "partial":
            self.counters.partials += 1
        else:
            self.counters.finals += 1
        try:
            if self.on_transcript is not None:
                self.on_transcript(gen, kind, text)
        except Exception:  # noqa: BLE001 - a UI bug must not kill the link
            log.exception("on_transcript callback failed")

    def _event(self, gen: int, msg: dict) -> None:
        if gen != self._gen:
            self.counters.stale_events_dropped += 1
            return
        try:
            if self.on_event is not None:
                self.on_event(gen, msg)
        except Exception:  # noqa: BLE001
            log.exception("on_event callback failed")

    # ------------------------------------------------------------------ state for the UI
    def _set_state(self, state: LinkState) -> None:
        if state is self._state:
            return
        self._state = state
        self._state_since = time.monotonic()
        if self.on_state is not None:
            try:
                self.on_state(self.snapshot())
            except Exception:  # noqa: BLE001
                log.exception("on_state callback failed")

    def snapshot(self) -> LinkSnapshot:
        now = time.monotonic()

        def age(t: float | None) -> float | None:
            return None if t is None else round(now - t, 2)

        return LinkSnapshot(
            state=self._state,
            generation=self._gen,
            state_age_s=round(now - self._state_since, 2),
            last_close=self._last_close,
            latency_ms=None if self._latency_ms is None else round(self._latency_ms, 1),
            last_send_age_s=age(self._last_send),
            last_server_msg_age_s=age(self._last_server_msg),
            queue_depth=self._queue.qsize() if self._queue is not None else 0,
            counters=replace(self.counters),
        )


def _join(committed: str, provisional: str) -> str:
    if not committed:
        return str(provisional or "")
    return f"{committed} {provisional}" if provisional else committed


def render_status_line(s: LinkSnapshot) -> str:
    """One line for the STT page header, built ONLY from the snapshot."""
    c = s.counters
    dropped = c.dropped_offline + c.dropped_queue_full + c.dropped_stale + c.send_failed
    rtt = "-" if s.latency_ms is None else f"{s.latency_ms:.0f}ms"
    line = (
        f"asr {s.state.value} g{s.generation} {s.state_age_s:.0f}s rtt {rtt} | "
        f"cap {c.captured} sent {c.sent} srv {c.server_rx_frames} drop {dropped} q {s.queue_depth} | "
        f"partial {c.partials} final {c.finals}"
    )
    if s.state is LinkState.ONLINE and not s.flowing and c.sent:
        line += " | no server reply for >3s"
    if s.state is not LinkState.ONLINE and s.last_close:
        line += f" | last: {s.last_close}"
    return line


# ---------------------------------------------------------------------- probe mode
FRAME_SAMPLES = 1600  # 100 ms @ 16 kHz


def synthetic_frames(seconds: float, dbfs: float = -30.0) -> Iterator[bytes]:
    amp = 32767 * 10 ** (dbfs / 20) * math.sqrt(2)
    n = 0
    for _ in range(int(seconds * 10)):
        samples = [int(amp * math.sin(2 * math.pi * 220 * (n + i) / 16000)) for i in range(FRAME_SAMPLES)]
        n += FRAME_SAMPLES
        yield struct.pack(f"<{FRAME_SAMPLES}h", *samples)


def wav_frames(path: str) -> Iterator[bytes]:
    with wave.open(path, "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            raise SystemExit("need 16 kHz mono 16-bit: ffmpeg -i in.wav -ac 1 -ar 16000 -sample_fmt s16 out.wav")
        while chunk := w.readframes(FRAME_SAMPLES):
            yield chunk.ljust(FRAME_SAMPLES * 2, b"\x00")


def _pace(client: AsrStreamClient, frames: Iterator[bytes], stop: threading.Event) -> None:
    """Imitates the capture callback thread: one frame every 100 ms."""
    deadline = time.monotonic()
    for frame in frames:
        if stop.is_set():
            return
        client.submit_frame_threadsafe(frame)
        deadline += 0.1
        time.sleep(max(0.0, deadline - time.monotonic()))


async def probe(args: argparse.Namespace) -> None:
    def on_transcript(gen: int, kind: str, text: str) -> None:
        print(f"  [g{gen}] {kind}: {text}")

    def on_event(gen: int, msg: dict) -> None:
        print(f"  [g{gen}] event: {msg.get('type')} {msg.get('reason') or msg.get('code') or ''}")

    start = SESSION_START if args.session_start else None
    client = AsrStreamClient(args.uri, on_transcript, session_start=start, on_event=on_event)
    client.start()
    for _ in range(100):
        if client.snapshot().state is LinkState.ONLINE:
            break
        await asyncio.sleep(0.1)
    print(render_status_line(client.snapshot()))
    frames = wav_frames(args.wav) if args.wav else synthetic_frames(args.seconds)
    stop = threading.Event()
    pacer = threading.Thread(target=_pace, args=(client, frames, stop), daemon=True)
    pacer.start()
    try:
        while pacer.is_alive():
            await asyncio.sleep(2.0)
            print(render_status_line(client.snapshot()))
        if args.clear and client.request_clear():
            print("  clear sent")
        if args.commit and client.request_commit():
            for _ in range(150):
                if client.counters.finals:
                    break
                await asyncio.sleep(0.1)
            print(f"  commit sent; finals={client.counters.finals}")
        await asyncio.sleep(0.5)
    finally:
        stop.set()
        snap = client.snapshot()
        await client.stop()
    c = snap.counters
    print("\nRESULT")
    print(f"  connects={c.connects} generation={snap.generation} last_close={snap.last_close}")
    print(f"  captured={c.captured} enqueued={c.enqueued} sent={c.sent} server_rx={c.server_rx_frames}")
    print(f"  dropped offline={c.dropped_offline} queue_full={c.dropped_queue_full} stale={c.dropped_stale}")
    print(f"  partials={c.partials} finals={c.finals} stale_events={c.stale_events_dropped}")
    if c.sent and not c.server_rx_frames:
        print("  NOTE: no server acks seen -- either the server is older than the ack protocol,")
        print("        or audio is not arriving.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("uri", nargs="?", default=DEFAULT_URI)
    parser.add_argument("--seconds", type=float, default=20.0)
    parser.add_argument("--wav", help="16 kHz mono PCM16 WAV to stream instead of a tone")
    parser.add_argument("--commit", action="store_true", help="send a commit at the end and wait for a final")
    parser.add_argument("--clear", action="store_true", help="send input.clear after the audio")
    parser.add_argument("--no-session-start", dest="session_start", action="store_false",
                        help="skip session.start (legacy parakeet :8765 accepts bare WS)")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(probe(parser.parse_args()))
