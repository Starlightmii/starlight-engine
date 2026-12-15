"""ASR configuration changes apply at a new generation, never inside a turn."""
import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest
from websockets.asyncio.server import serve

import live_asr as L
import service_asr as S


def config(backend="service", suffix="a"):
    return {"backend": backend, "service_http": "http://fixture-" + suffix,
            "service_ws": "ws://fixture-" + suffix + "/stream",
            "legacy_ws": "ws://legacy-" + suffix + "/ws"}


@pytest.fixture
def selected(monkeypatch):
    value = config()
    monkeypatch.setattr(L, "get_asr_config", lambda: dict(value))
    monkeypatch.setattr(S, "get_asr_config", lambda: dict(value))
    monkeypatch.setattr(S.ServiceASRStream, "_ensure_gate", lambda self: None)
    return value


class Fake:
    def __init__(self, backend, *, alive=False, active=False, can_stop=True):
        self.backend = backend
        self.active = active
        self._thread = SimpleNamespace(is_alive=lambda: alive)
        self.can_stop = can_stop
        self.stops = []
        self.starts = []
        self.on_partial = lambda text: None
        self._final = "preserved old final"
    def stop(self, timeout):
        self.stops.append(timeout)
        return self.can_stop
    def start(self):
        self.starts.append(dict(self._next_config))
        return True


def test_active_turn_is_not_reconfigured_or_claimed_as_new_generation(selected):
    old = Fake("service", alive=True, active=True)
    callback = old.on_partial
    selected.update(config("legacy", "b"))
    stream, started = L.next_start(old)
    assert stream is old and started is False
    assert old.stops == [] and old.starts == []
    assert old.on_partial is callback
    assert old._final == "preserved old final"


def test_still_closing_worker_prevents_replacement_and_start(selected, monkeypatch):
    old = Fake("legacy", alive=True, can_stop=False)
    monkeypatch.setattr(L, "make_live_asr_stream", lambda *a, **k: pytest.fail("overlapping ASR protocol"))
    stream, started = L.next_start(old, stop_timeout=.01)
    assert stream is old and not started
    assert old.stops == [.01] and old.starts == []


def test_backend_change_builds_correct_protocol_preserves_callback_and_old_final(selected, monkeypatch):
    old = Fake("legacy")
    starts = []
    def start(self):
        starts.append(dict(self._next_config))
        return True
    monkeypatch.setattr(S.ServiceASRStream, "start", start)
    stream, started = L.next_start(old)
    assert isinstance(stream, S.ServiceASRStream) and started
    assert stream.on_partial is old.on_partial
    assert old._final == "preserved old final"
    assert starts == [config()]


def test_endpoint_only_change_reuses_protocol_with_one_new_snapshot(selected):
    old = Fake("service")
    selected.update(config("service", "b"))
    stream, started = L.next_start(old)
    assert stream is old and started
    assert old.starts == [config("service", "b")]
    selected["service_ws"] = "ws://changed-again.invalid"
    assert old._next_config["service_ws"] == "ws://fixture-b/stream"


def test_explicit_callback_is_preserved_on_reused_stream(selected):
    old = Fake("service")
    callback = lambda value: None
    stream, started = L.next_start(old, callback)
    assert started and stream.on_partial is callback


async def until(predicate, timeout=2):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        await asyncio.sleep(.01)
    return False


@pytest.mark.parametrize("backend", ["service", "legacy"])
def test_endpoint_is_frozen_during_connect_and_changes_only_on_next_start(selected, monkeypatch, backend):
    async def scenario():
        counts = {"a": 0, "b": 0}
        readiness = []
        def handler(which):
            async def run(ws):
                counts[which] += 1
                async for raw in ws:
                    if backend == "service" and isinstance(raw, str):
                        item = json.loads(raw)
                        if item.get("type") == "session.start":
                            await ws.send(json.dumps({"type": "session.created"}))
                        if item.get("type") == "session.close":
                            return
            return run
        async with serve(handler("a"), "127.0.0.1", 0) as a, serve(handler("b"), "127.0.0.1", 0) as b:
            urls = {key: "ws://127.0.0.1:" + str(server.sockets[0].getsockname()[1])
                    for key, server in (("a", a), ("b", b))}
            selected.update(config(backend))
            selected.update(service_ws=urls["a"], legacy_ws=urls["a"])
            monkeypatch.setattr(S, "_default_vocabulary", lambda: ["fixture"])
            monkeypatch.setattr(S, "_wait_ready", lambda timeout, config=None:
                                readiness.append(dict(config)) or True)
            cls = S.ServiceASRStream if backend == "service" else L.LiveASRStream
            real_stream = cls._stream
            release = threading.Event()
            async def delayed(self):
                await asyncio.to_thread(release.wait, 2)
                return await real_stream(self)
            monkeypatch.setattr(cls, "_stream", delayed)
            stream = None
            try:
                stream, started = L.next_start(None)
                assert started
                selected.update(service_http="http://fixture-b", service_ws=urls["b"], legacy_ws=urls["b"])
                release.set()
                assert await until(lambda: counts["a"] == 1 and stream._connected.is_set())
                assert counts["b"] == 0
                assert stream.stats()["endpoint"] == urls["a"]
                if backend == "service":
                    assert readiness[0]["service_http"] == "http://fixture-a"
                assert await asyncio.to_thread(stream.stop, 1)
                stream, started = L.next_start(stream)
                assert started
                assert await until(lambda: counts["b"] == 1 and stream._connected.is_set())
                assert stream.stats()["endpoint"] == urls["b"]
                if backend == "service":
                    assert readiness[-1]["service_http"] == "http://fixture-b"
            finally:
                release.set()
                if stream is not None:
                    await asyncio.to_thread(stream.stop, 1)
    asyncio.run(scenario())
