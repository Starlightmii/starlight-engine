import threading

import numpy as np

import command_buffer as C


def test_synchronous_stop_keeps_next_turn_started_in_callback():
    buf = C.CommandBuffer()
    heard = []
    def ready(data):
        heard.append(data["audio"].tolist())
        if len(heard) == 1:
            buf.start([np.array([21, 22], dtype=np.int16)])
    buf.on_command_ready = ready
    buf.start([np.array([10], dtype=np.int16)])
    buf.stop()
    assert buf.stats()["buffer_samples"] == 2
    buf.stop()
    assert heard == [[10], [21, 22]]
    assert buf.stats()["buffer_samples"] == 0


def test_empty_stop_is_delivered_once_and_cancel_does_not_deliver():
    buf = C.CommandBuffer()
    events = []
    buf.on_command_ready = events.append
    buf.start()
    buf.stop()
    buf.stop()
    buf.start([np.array([3], dtype=np.int16)])
    buf.cancel()
    buf.stop()
    assert len(events) == 1 and events[0]["chunks"] == 0
    assert not buf.stats()["recording"] and buf.stats()["buffer_samples"] == 0


def test_auto_endpoint_uses_elapsed_time_and_detaches_before_callback(monkeypatch):
    ticks = iter([1.0, 1.5, 2.0])
    monkeypatch.setattr(C.time, "monotonic", lambda: next(ticks))
    buf = C.CommandBuffer(max_duration=1)
    completed = threading.Event()
    payloads = []
    def ready(data):
        payloads.append(data)
        completed.set()
    buf.on_command_ready = ready
    buf.start()
    buf.add_chunk(np.array([1], dtype=np.int16))
    buf.add_chunk(np.array([2], dtype=np.int16))
    buf.stop()
    assert completed.wait(1)
    assert [x["audio"].tolist() for x in payloads] == [[1, 2]]
    assert not buf.stats()["recording"]
