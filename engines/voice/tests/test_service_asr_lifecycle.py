"""Socket lifecycle regressions; real loopback WebSocket, no GPU or mic."""
import asyncio
import json
import time
import numpy as np
import service_asr as mod
from websockets.asyncio.server import serve

async def until(pred, seconds=3):
    deadline = time.monotonic()+seconds
    while time.monotonic()<deadline:
        if pred(): return True
        await asyncio.sleep(.02)
    return False

def setup(monkeypatch, url):
    monkeypatch.setattr(mod,"get_asr_config",lambda:{"service_ws":url})
    monkeypatch.setattr(mod,"_default_vocabulary",lambda:["moonlight"])
    monkeypatch.setattr(mod,"_wait_ready",lambda timeout, config=None:True)
    monkeypatch.setattr(mod,"KEEPALIVE_S",.10)
    monkeypatch.setattr(mod,"QUEUE_POLL_S",.02)
    monkeypatch.setattr(mod.ServiceASRStream,"_ensure_gate",lambda self:None)

def test_idle_keepalive_preserves_vocabulary_and_final(monkeypatch):
    async def run():
        messages=[]
        async def handler(ws):
            async for raw in ws:
                if isinstance(raw,bytes): continue
                data=json.loads(raw);messages.append(data)
                if data["type"]=="session.start":
                    await ws.send(json.dumps({"type":"session.created"}))
                elif data["type"]=="input.commit":
                    await ws.send(json.dumps({"type":"transcript.final","text":"hello"}))
                elif data["type"]=="session.close":
                    return
        async with serve(handler,"127.0.0.1",0) as srv:
            setup(monkeypatch,f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}")
            stream=mod.ServiceASRStream()
            try:
                assert stream.start()
                assert await until(lambda:stream.stats()["connected"])
                assert await until(lambda:any(m["type"]=="session.update" for m in messages))
                assert next(m for m in messages if m["type"]=="session.update")["vocabulary"]==["moonlight"]
                stream.send_chunk(np.ones(1600,dtype=np.int16))
                assert await asyncio.to_thread(stream.finish,2)=="hello"
                assert await until(lambda:not stream.active and not stream._connected.is_set())
            finally:
                await asyncio.to_thread(stream.stop)
    asyncio.run(run())

def test_closed_server_releases_active_and_can_reconnect(monkeypatch):
    async def run():
        count=0
        async def handler(ws):
            nonlocal count
            count+=1
            await ws.recv()
            await ws.send(json.dumps({"type":"session.created"}))
            if count==1:
                await ws.send(json.dumps({"type":"session.closed","reason":"idle"}))
                return
            async for raw in ws:
                if isinstance(raw,str) and json.loads(raw)["type"]=="session.close":
                    return
        async with serve(handler,"127.0.0.1",0) as srv:
            setup(monkeypatch,f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}")
            stream=mod.ServiceASRStream()
            try:
                stream.start()
                assert await until(lambda:count==1 and not stream.active)
                assert stream.finish(timeout=.1)==""
                assert stream.start()
                assert await until(lambda:count==2 and stream.stats()["connected"])
            finally:
                await asyncio.to_thread(stream.stop)
    asyncio.run(run())

def test_asr_start_never_waits_for_readiness(monkeypatch):
    monkeypatch.setattr(mod.ServiceASRStream,"_ensure_gate",lambda self:None)
    class Slow(mod.ServiceASRStream):
        async def _stream(self):
            await asyncio.sleep(.35)
    st=Slow()
    t=time.monotonic()
    st.start()
    assert time.monotonic()-t<.2
    assert st.stop(timeout=1)
