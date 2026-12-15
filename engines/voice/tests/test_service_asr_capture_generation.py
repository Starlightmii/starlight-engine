"""Captured finish/cancel operations must never affect a later ASR turn."""
import queue
import threading

import numpy as np
import pytest

import service_asr as S


class HeldCompletion(threading.Event):
    """Pause a final notification after the old worker has released its slot."""
    def __init__(self):
        super().__init__()
        self.waiting = threading.Event()
        self.release = threading.Event()

    def wait(self, timeout=None):
        self.waiting.set()
        assert self.release.wait(2), "test did not release old final"
        return True


def test_late_finish_does_not_stop_a_new_capture(monkeypatch):
    monkeypatch.setattr(S, "get_asr_config", lambda: {"backend": "service", "service_ws": "ws://fixture.invalid"})
    monkeypatch.setattr(S.ServiceASRStream, "_ensure_gate", lambda self: None)
    worker_release = threading.Event()
    monkeypatch.setattr(S.ServiceASRStream, "_run", lambda self: worker_release.wait(2))
    stream = S.ServiceASRStream()
    stream.active = True
    stream._server_utt_open = True
    completion = HeldCompletion()
    stream._final_ready = completion
    result = []
    waiter = threading.Thread(target=lambda: result.append(stream.finish(timeout=1)), daemon=True)
    waiter.start()
    try:
        assert completion.waiting.wait(1)
        # The server finalized and its worker exited, but the caller has not
        # resumed yet. A new capture is now permitted to claim the same helper.
        stream._final = "old capture"
        stream.active = False
        stream._thread = None
        assert stream.start()
        stream.send_chunk(np.ones(160, dtype=np.int16))
        completion.release.set()
        waiter.join(1)
        assert not waiter.is_alive()
        assert stream.active, "old finish deactivated the new capture"
        assert S._STOP not in list(stream._send_q.queue)
        assert stream.last_final == ""
        assert result == [""]
    finally:
        completion.release.set()
        worker_release.set()
        waiter.join(1)
        stream.stop(timeout=1)


def test_cancel_releases_a_waiting_finish_without_final(monkeypatch):
    stream = S.ServiceASRStream()
    stream.active = True
    stream._server_utt_open = True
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
        waiter.join(.25)
        assert not waiter.is_alive(), "cancel did not release the finish waiter"
        assert result == [""]
        assert not stream.active
    finally:
        stream._final_ready.set()
        waiter.join(2)


def test_cancelled_authoritative_final_is_not_returned():
    stream = S.ServiceASRStream()
    stream.active = False
    stream._final = "discarded capture"
    stream._final_ready.set()
    stream.cancel()
    assert stream.finish(timeout=0) == ""


def test_uncancelled_autofinal_remains_available():
    stream = S.ServiceASRStream()
    stream.active = False
    stream._final = "complete capture"
    stream._final_ready.set()
    assert stream.finish(timeout=0) == "complete capture"
