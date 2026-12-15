"""A slow WAV decode must not block the WebSocket/server event loop."""
import asyncio
import threading
import numpy as np
from asr_service import server as S

def test_wav_decode_runs_off_loop(monkeypatch):
    class Upload:
        async def read(self): return b"fixture"
    class Request:
        async def form(self): return {"file":Upload()}
    monkeypatch.setattr(S.ENGINE,"health_state",lambda:"ready")
    monkeypatch.setattr(type(S.WORKER),"alive",property(lambda _:True))
    async def run():
        loop_tid=threading.get_ident()
        def decode(data):
            assert threading.get_ident()!=loop_tid
            return np.zeros(1600,dtype=np.float32),.1
        monkeypatch.setattr(S,"decode_wav",decode)
        response=await S.transcriptions(Request())
        assert isinstance(response,dict) and response.get("text")==""
    asyncio.run(run())

def test_worker_warmup_is_not_a_failed_engine():
    from types import SimpleNamespace
    from asr_service.engine import Engine
    state=SimpleNamespace(status="worker_warmup",degraded=False)
    assert Engine.health_state(state)=="warming"
