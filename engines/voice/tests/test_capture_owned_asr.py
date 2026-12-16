import numpy as np
from service_asr import ServiceASRStream

def test_confirmed_capture_keeps_every_pcm_sample():
    s=ServiceASRStream()
    s.active=True
    class Reject:
        def process_chunk(self,_):
            raise AssertionError("capture-owned turn must not be gated again")
    s._gate=Reject()
    assert s.accept_confirmed_capture()
    chunks=[np.arange(1280,dtype=np.int16),np.ones(1280,dtype=np.int16)]
    for x in chunks:s.send_chunk(x)
    assert s._send_q.get_nowait()==chunks[0].tobytes()
    assert s._send_q.get_nowait()==chunks[1].tobytes()
    assert s.stats()["vad_gate"]=="capture"
    assert s._sent_ms==160 and s._server_utt_open
    assert not s.accept_confirmed_capture()
