"""Legacy ASR generations must release sockets/workers and recover cleanly."""
import asyncio
import json
import queue
import threading
import time

import numpy as np
import pytest
from websockets.asyncio.server import serve

import live_asr as L


async def until(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(.01)
    return False


def test_failed_worker_releases_active_and_unblocks_finish():
    class Broken(L.LiveASRStream):
        async def _stream(self):
            raise RuntimeError("synthetic connection failure")
    stream = Broken()
    stream.active = True
    stream._connected.set()
    stream._run()
    assert stream.active is False
    assert not stream._connected.is_set()
    assert stream._final_ready.is_set()
    assert stream.finish(.01) == ""


def test_stop_releases_inactive_but_live_worker():
    stream = L.LiveASRStream()
    stopped = threading.Event()
    def worker():
        try:
            stream._send_q.get(timeout=2)
        finally:
            stopped.set()
    thread = threading.Thread(target=worker, daemon=True)
    stream._thread = thread
    thread.start()
    stream.active = False
    try:
        assert stream.stop(timeout=.5) is True
        assert stopped.is_set() and not thread.is_alive()
    finally:
        stream._send_q.put(L._STOP)
        thread.join(timeout=2)


def test_new_generation_waits_for_previous_worker_instead_of_reusing_queue():
    release = threading.Event()
    started = threading.Event()
    class Quick(L.LiveASRStream):
        async def _stream(self):
            started.set()
            self._connected.set()
    stream = Quick()
    old = threading.Thread(target=lambda: release.wait(2), daemon=True)
    old.start()
    stream._thread = old
    stream.active = False
    try:
        assert stream.start() is False
        assert stream._thread is old
        assert not started.is_set()
    finally:
        release.set()
        old.join(timeout=2)
        stream.stop(timeout=1)


def test_stale_active_recovers_after_dead_worker():
    class Quick(L.LiveASRStream):
        async def _stream(self):
            self._connected.set()
    stream = Quick()
    stream.active = True
    stream._thread = None
    assert stream.start() is True
    stream._thread.join(timeout=1)
    assert not stream._thread.is_alive()
    assert stream.active is False
    assert stream.stop() is True


def test_legacy_start_does_not_wait_on_microphone_capture_thread():
    class Slow(L.LiveASRStream):
        async def _stream(self):
            await asyncio.sleep(.3)
    stream = Slow()
    before = time.monotonic()
    try:
        assert stream.start() is True
        assert time.monotonic() - before < .2
    finally:
        stream.stop(timeout=1)


def test_timed_out_partial_is_not_mistaken_for_final_transcript():
    stream = L.LiveASRStream()
    stream.active = True
    stream.last_partial = "unfinished words"
    assert stream.finish(timeout=0) == ""
    assert stream.last_final == ""
    assert stream._connect_failed.is_set()


def test_authoritative_final_survives_worker_closing_before_finish():
    stream = L.LiveASRStream()
    stream.active = False
    stream._final = "complete words"
    assert stream.finish(timeout=0) == "complete words"
    assert stream.last_final == "complete words"


def test_remote_close_releases_legacy_slot_and_next_start_reconnects(monkeypatch):
    async def run():
        connections = []
        async def handler(ws):
            connections.append(ws)
            if len(connections) == 1:
                await ws.close()
            else:
                async for raw in ws:
                    if isinstance(raw, str) and json.loads(raw).get("type") == "end":
                        await ws.send(json.dumps({"final": "full transcript"}))
                        return
        async with serve(handler, "127.0.0.1", 0) as server:
            url = "ws://127.0.0.1:" + str(server.sockets[0].getsockname()[1])
            monkeypatch.setattr(L, "get_asr_config", lambda: {"legacy_ws": url})
            stream = L.LiveASRStream()
            try:
                assert await asyncio.to_thread(stream.start) is True
                assert await until(lambda: len(connections) == 1 and not stream.active)
                assert stream.finish(.01) == ""
                assert await asyncio.to_thread(stream.start) is True
                assert await until(lambda: len(connections) == 2 and stream._connected.is_set())
                stream.send_chunk(np.ones(160, dtype=np.int16))
                assert await asyncio.to_thread(stream.finish, 1) == "full transcript"
                assert await until(lambda: not stream.active)
            finally:
                await asyncio.to_thread(stream.stop, 1)
    asyncio.run(run())
