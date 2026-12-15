import sys
from pathlib import Path
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import lite_server as server

def test_long_text_chunking_preserves_words():
    text=" ".join(["This is a moderately long test sentence."]*10)
    chunks=server._speech_chunks(text)
    assert " ".join(chunks)==text
    assert max(map(len,chunks))<=96

def test_numpy_dict_audio():
    pcm,sr=server._to_pcm({"audio":np.array([0., .4, -.5]),"sample_rate":24000})
    assert len(pcm)==6 and sr==24000

def test_synthesis_multiple_chunks_returns_one_pcm():
    class Fake:
        def infer(self,text,**kw):
            assert len(text)<=96
            return np.ones(8,dtype=np.float32)*.1,32000
    pcm,sr=server._infer_bounded(Fake()," ".join(["sample"]*40),{})
    assert len(pcm)>16 and sr==32000
