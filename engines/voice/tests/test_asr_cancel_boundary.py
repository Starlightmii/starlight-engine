"""Cancellation abandons queued audio and final waits, without a real device."""
import asyncio
import threading

import pytest

import live_asr as L
import service_asr as S


@pytest.mark.parametrize("module,stream_type", [(L, L.LiveASRStream), (S, S.ServiceASRStream)])
@pytest.mark.parametrize("action", ["cancel", "stop"])
def test_close_does_not_drain_obsolete_audio(monkeypatch, module, stream_type, action):
    import websockets
    stream = stream_type()
    stream.active = True
    stream._session_config = {"legacy_ws": "ws://fixture.invalid",
                              "service_ws": "ws://fixture.invalid"}
    for _ in range(5):
        stream._send_q.put_nowait(b"obsolete audio fixture")
    sent = []

    class Socket:
        async def send(self, item):
            sent.append(item)
            if isinstance(item, bytes):
                if action == "cancel":
                    stream.cancel()
                else:
                    stream.stop(timeout=0)
        async def recv(self):
            await asyncio.Event().wait()

    class Connection:
        async def __aenter__(self):
            return Socket()
        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(websockets, "connect", lambda *args, **kwargs: Connection())
    monkeypatch.setattr(S, "_wait_ready", lambda *args, **kwargs: True)
    monkeypatch.setattr(S, "_default_vocabulary", lambda: [])
    asyncio.run(stream._stream())
    audio = [item for item in sent if isinstance(item, bytes)]
    assert len(audio) == 1, "capture close drained audio queued before cancellation"
    assert not stream.active


def test_legacy_cancel_releases_waiter_and_invalidates_final(monkeypatch):
    stream = L.LiveASRStream()
    stream.active = True
    waiting = threading.Event()
    original_wait = stream._final_ready.wait
    def wait(timeout=None):
        waiting.set()
        return original_wait(timeout)
    monkeypatch.setattr(stream._final_ready, "wait", wait)
    result = []
    waiter = threading.Thread(target=lambda: result.append(stream.finish(timeout=1)), daemon=True)
    waiter.start()
    try:
        assert waiting.wait(1)
        stream.cancel()
        stream._final = "late obsolete result"
        waiter.join(.25)
        assert not waiter.is_alive(), "cancel did not release legacy finish waiter"
        assert result == [""]
        assert stream.finish(timeout=0) == ""
    finally:
        stream._final_ready.set()
        waiter.join(2)


def test_legacy_cancel_does_not_destroy_a_previous_final_receipt():
    stream = L.LiveASRStream()
    stream._final = "prior capture"
    stream.last_final = "prior capture"
    stream.cancel()
    assert stream.finish(timeout=0) == ""
    assert stream.last_final == "prior capture"
