"""Tests for asr_client_supervisor — generation fencing, thread bridge,
drop-oldest accounting and close attribution (2026-10-18).

The client side of the 1011 story: exactly one supervisor task; a reader that
always drains; audio entering the loop only via call_soon_threadsafe; and
distinct counters for captured / enqueued / sent / dropped / acknowledged.

Run:  pytest engines/voice/tests/test_asr_client_supervisor.py -v
"""
import asyncio
import json
import os
import sys
import threading
import time

from websockets.asyncio.server import serve

_VOICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.abspath(_VOICE_DIR))

from asr_client_supervisor import (  # noqa: E402
    AsrStreamClient, LinkState, describe_close_exc,
)

PCM = b"\x00\x01" * 1600


async def _wait_for(pred, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        await asyncio.sleep(0.02)
    return False


def _scenario(coro_factory):
    return asyncio.run(coro_factory())


def test_happy_path_handshake_frames_ack_and_final():
    async def scenario():
        seen = {"start": None, "frames": 0, "committed": 0}

        async def handler(ws):
            async for raw in ws:
                if isinstance(raw, str):
                    msg = json.loads(raw)
                    if msg.get("type") == "session.start":
                        seen["start"] = msg
                        await ws.send(json.dumps({"type": "session.created",
                                                  "session_id": "ses_test"}))
                    elif msg.get("type") == "input.commit":
                        seen["committed"] += 1
                        await ws.send(json.dumps({"type": "transcript.final",
                                                  "text": "hello world",
                                                  "utterance_id": "u1"}))
                    continue
                seen["frames"] += 1
                if seen["frames"] == 1:
                    await ws.send(json.dumps({"type": "transcript.partial",
                                              "committed": "hel", "provisional": "lo"}))
                await ws.send(json.dumps({"type": "ack", "rx_frames": seen["frames"],
                                          "processed_frames": seen["frames"],
                                          "dropped_frames": 0, "rx_ms": seen["frames"] * 100}))

        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            got = []
            events = []
            client = AsrStreamClient(
                f"ws://127.0.0.1:{port}/v1/asr/stream",
                lambda gen, kind, text: got.append((gen, kind, text)),
                on_event=lambda gen, msg: events.append(msg.get("type")),
                backoff_initial=0.05)
            client.start()
            assert await _wait_for(lambda: client.snapshot().state is LinkState.ONLINE)

            # audio arrives from a capture thread -> call_soon_threadsafe path
            for _ in range(3):
                t = threading.Thread(target=client.submit_frame_threadsafe, args=(PCM,))
                t.start()
                t.join()

            assert await _wait_for(lambda: client.counters.sent == 3)
            assert await _wait_for(lambda: client.counters.server_rx_frames == 3)
            assert seen["start"] and seen["start"]["audio"]["sample_rate"] == 16000

            assert client.request_commit()
            assert await _wait_for(lambda: client.counters.finals == 1)
            assert seen["committed"] == 1

            snap = client.snapshot()
            c = snap.counters
            assert c.captured == 3 and c.enqueued == 3 and c.sent == 3
            assert c.dropped_offline == 0 and c.dropped_queue_full == 0
            assert (snap.generation, "partial", "hel lo") in got or any(
                k == "partial" and t == "hel lo" for _, k, t in got)
            assert any(k == "final" and t == "hello world" for _, k, t in got)
            assert "session.created" in events
            await client.stop()
            assert client.snapshot().state is LinkState.STOPPED

    _scenario(scenario)


def test_stale_generation_events_are_dropped():
    async def scenario():
        got = []
        client = AsrStreamClient("ws://127.0.0.1:1/none", lambda *a: got.append(a))
        client._gen = 2
        client._emit(1, "final", "from a dead socket")
        client._emit(2, "final", "current")
        assert client.counters.stale_events_dropped == 1
        assert got == [(2, "final", "current")]

    _scenario(scenario)


def test_put_drops_oldest_and_never_touches_controls():
    async def scenario():
        client = AsrStreamClient("ws://127.0.0.1:1/none", queue_frames=2)
        client._queue = asyncio.Queue(maxsize=2)
        client._state = LinkState.ONLINE
        client._put(b"a")
        client._put(b"b")
        client._put(b"c")  # full -> "a" evicted
        assert client.counters.enqueued == 3
        assert client.counters.dropped_queue_full == 1
        assert client._queue.get_nowait() == b"b"
        assert client.snapshot().queue_depth == 1

    _scenario(scenario)


def test_reconnect_bumps_generation_and_flushes_stale_audio():
    async def scenario():
        conns = {"n": 0}

        async def handler(ws):
            conns["n"] += 1
            if conns["n"] == 1:
                # accept one frame then drop the socket hard (generation 1 dies)
                await ws.recv()
                await ws.close(code=1011, reason="synthetic failure")
                return
            async for raw in ws:  # second connection: stay up
                if isinstance(raw, str) and json.loads(raw).get("type") == "input.commit":
                    await ws.send(json.dumps({"type": "transcript.final", "text": "second gen"}))

        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            got = []
            client = AsrStreamClient(f"ws://127.0.0.1:{port}/x",
                                     lambda g, k, t: got.append((g, k, t)),
                                     backoff_initial=0.05)
            client.start()
            assert await _wait_for(lambda: client.counters.connects >= 1)
            assert await _wait_for(
                lambda: client.counters.connects >= 2 and
                client.snapshot().state is LinkState.ONLINE)
            assert client.snapshot().generation >= 2
            assert "server closed 1011" in (client.snapshot().last_close or "")
            client.request_commit()
            assert await _wait_for(lambda: client.counters.finals == 1)
            gen = client.snapshot().generation
            assert got == [(gen, "final", "second gen")]
            await client.stop()

    _scenario(scenario)


def test_describe_close_exc_names_the_direction():
    class Boom(OSError):
        pass
    text = describe_close_exc(Boom("connection refused"))
    assert text.startswith("Boom: connection refused")
