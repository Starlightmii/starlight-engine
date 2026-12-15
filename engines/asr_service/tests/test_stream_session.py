"""Reader/decoder split tests for the WS streaming session (2026-10-18).

The old single-loop session awaited model inference inline: uvicorn stopped
reading the transport mid-decode, both keepalives deadlocked, and healthy
clients got "1011 keepalive ping timeout" from a merely-busy server. The fix
is the reference architecture: a reader task that ONLY receives/enqueues
(so ping/pong/close frames stay serviced), a decoder that owns inference, a
bounded queue that drops the OLDEST frame when full, and per-connection
counters (rx/processed/dropped) surfaced on /health and in logs.

Uses a faked engine/worker so no model is loaded.

Run:  pytest engines/asr_service/tests/test_stream_session.py -v
"""
import asyncio
import concurrent.futures
import json

import pytest
from fastapi.testclient import TestClient

from asr_service import server as S


class FakeStream:
    def __init__(self, uid):
        self.utt_id = uid
        self.samples_total = 0
        self.samples_added = 0
        self.audio_end_ms = 0
        self.t_first_audio = None
        self.chunk_log = []


def _inline_future(fn, *args, **kwargs):
    fut = concurrent.futures.Future()
    try:
        fut.set_result(fn(*args, **kwargs))
    except BaseException as e:  # noqa: BLE001 - delivered to the awaiting caller
        fut.set_exception(e)
    return fut


@pytest.fixture
def wired(monkeypatch):
    monkeypatch.setattr(S.ENGINE, "health_state", lambda: "ready")
    monkeypatch.setattr(type(S.WORKER), "alive", property(lambda _: True))
    monkeypatch.setattr(S.ENGINE, "new_stream", lambda uid: FakeStream(uid))

    def fake_step(st, pcm):
        st.samples_total += int(pcm.size)
        st.samples_added += int(pcm.size)
        st.audio_end_ms = int(st.samples_total * 1000 / 16000)
        return {"ran": True, "text": f"heard {st.samples_total} samples"}

    def fake_finalize(st):
        return {"text": "final words"}

    monkeypatch.setattr(S.ENGINE, "step", fake_step)
    monkeypatch.setattr(S.ENGINE, "finalize", fake_finalize)
    monkeypatch.setattr(S.ENGINE, "utterance_timing", lambda st: {})
    monkeypatch.setattr(S.WORKER, "submit_stream", _inline_future)
    return S


def _start_msg():
    return json.dumps({
        "type": "session.start",
        "audio": {"encoding": "pcm_s16le", "sample_rate": 16000, "channels": 1},
        "client": "test",
    })


def test_stream_happy_path_partial_final_ack(wired):
    client = TestClient(wired.app)
    pcm = b"\x00\x01" * 1600  # 1600 samples = 100 ms
    with client.websocket_connect("/v1/asr/stream") as ws:
        ws.send_text(_start_msg())
        created = ws.receive_json()
        assert created["type"] == "session.created"

        for _ in range(10):
            ws.send_bytes(pcm)
        # ack lands after 10 processed frames (reference ack contract)
        kinds = []
        ack = None
        while ack is None:
            msg = ws.receive_json()
            kinds.append(msg["type"])
            if msg["type"] == "ack":
                ack = msg
        assert ack["rx_frames"] == 10 and ack["processed_frames"] == 10
        assert ack["dropped_frames"] == 0
        assert "transcript.partial" in kinds

        ws.send_text(json.dumps({"type": "input.commit"}))
        final = None
        while final is None:
            msg = ws.receive_json()
            if msg["type"] == "transcript.final":
                final = msg
        assert final["text"] == "final words"
        assert final["timing"]["finalizer"] == wired.CFG.finalizer


def test_enqueue_drops_oldest_audio_and_counts():
    q = asyncio.Queue(maxsize=2)
    stats = S._ConnStats()
    S._enqueue(q, ("pcm", b"a", 0.0), stats)
    S._enqueue(q, ("pcm", b"b", 0.0), stats)
    S._enqueue(q, ("pcm", b"c", 0.0), stats)  # full: drops b"a"
    assert stats.dropped_frames == 1
    assert q.get_nowait()[1] == b"b"
    # a control frame falling off the queue is counted separately (and loud)
    q2 = asyncio.Queue(maxsize=1)
    stats2 = S._ConnStats()
    S._enqueue(q2, ("text", "{}", 0.0), stats2)
    S._enqueue(q2, ("text", "{}", 0.0), stats2)
    assert stats2.dropped_control == 1 and stats2.dropped_frames == 0


def test_reader_parses_nothing_and_survives_disconnect():
    class FakeWS:
        def __init__(self, msgs):
            self.msgs = list(msgs)

        async def receive(self):
            if self.msgs:
                return self.msgs.pop(0)
            return {"type": "websocket.disconnect"}

    async def scenario():
        q = asyncio.Queue(maxsize=10)
        stats = S._ConnStats()
        await S._ws_reader(FakeWS([
            {"type": "websocket.receive", "bytes": b"\x00\x00" * 1600},
            {"type": "websocket.receive", "text": "not json at all"},
        ]), q, stats)
        items = []
        while not q.empty():
            items.append(q.get_nowait())
        return stats, items

    stats, items = asyncio.run(scenario())
    assert stats.rx_frames == 1
    assert [i[0] for i in items] == ["pcm", "text", "disconnect"]


def test_health_reports_stream_and_loop_lag_counters():
    body = S._health_body()
    assert "loop_lag" in body and "streams" in body
    for key in ("rx_frames", "processed_frames", "dropped_frames"):
        assert key in body["streams"]
    assert "loop_lag_max_ms" in body["loop_lag"]
