import numpy as np
from service_asr import ServiceASRStream
def test_short_pause_does_not_duplicate_samples():
    class Gate:
        def __init__(self):self.states=iter([True,True,False,True,True])
        def process_chunk(self,x): return {"is_speech":next(self.states)}
    st=ServiceASRStream()
    st.active=True
    st._gate=Gate()
    st._preroll_samples=4800
    for i in range(5):st.send_chunk(np.full(1280,i+1,dtype=np.int16))
    items=list(st._send_q.queue)
    audio=np.frombuffer(b"".join(x for x in items if isinstance(x,bytes)),dtype=np.int16)
    expected=np.repeat(np.arange(1,6,dtype=np.int16),1280)
    assert np.array_equal(audio,expected)

def test_lost_final_requires_batch_retry():
    st=ServiceASRStream()
    st.active=True
    st._server_utt_open=True
    st.last_partial="incomplete text"
    assert st.finish(timeout=0)==""
    assert st._connect_failed.is_set()



def test_short_first_word_survives_pause_until_pipeline_commit():
    from service_asr import _CLEAR, _Onset

    class Gate:
        def __init__(self):
            # 160 ms of speech, 960 ms pause, 160 ms more speech. The pause
            # exceeds the old transport clear timer, but not direct VAD's hold.
            self.states = iter([True, True] + [False] * 12 + [True, True])

        def process_chunk(self, _):
            return {"is_speech": next(self.states)}

    stream = ServiceASRStream()
    stream.active = True
    stream._gate = Gate()
    for i in range(16):
        stream.send_chunk(np.full(1280, i + 1, dtype=np.int16))

    wire = list(stream._send_q.queue)
    assert _CLEAR not in wire
    assert sum(isinstance(item, _Onset) for item in wire) == 1
    assert stream._server_utt_open
    samples = np.frombuffer(b"".join(w for w in wire if isinstance(w, bytes)), dtype=np.int16)
    assert np.count_nonzero(samples == 1) == 1280
    assert np.count_nonzero(samples == 16) == 1280



def test_prepare_loads_gate_without_falling_back(monkeypatch):
    import sys
    from types import SimpleNamespace
    import service_asr

    class Gate:
        _vad = object()
        _backend_name = "fixture"

    monkeypatch.setitem(sys.modules, "vad_gate_firered", SimpleNamespace(VADGateFireRed=Gate))
    monkeypatch.setattr(service_asr, "_gate_enabled", lambda: True)
    stream = ServiceASRStream()
    stream.prepare()
    assert isinstance(stream._gate, Gate)
    assert stream.stats()["vad_gate"] == "vad"
    stream.prepare()
    assert stream.stats()["vad_gate"] == "vad"
