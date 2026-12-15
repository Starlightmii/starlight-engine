"""Bounded result lookup, disconnect recovery and owner-only access."""
import threading
import time
import pytest
from test_permissions_http import api
from chat_receipts import Receipts
import chat_receipts

def test_cache_capacity_expiry_and_no_live_eviction(monkeypatch):
    clock=[0.]
    monkeypatch.setattr(chat_receipts,"MAX_RESULTS",2)
    cache=Receipts(clock=lambda:clock[0])
    a,b,c="a"*32,"b"*32,"c"*32
    assert cache.reserve(a)=="accepted"
    assert cache.reserve(a)=="duplicate"
    assert cache.reserve(b)=="accepted"
    assert cache.reserve(c)=="full"
    cache.finish(b,200,{"response":"done"})
    assert cache.lookup(b)["result"]=={"response":"done"}
    clock[0]+=chat_receipts.TTL+1
    assert cache.lookup(b) is None
    assert cache.lookup(a)["request_state"]=="running"
    assert cache.reserve(c)=="accepted"

def test_async_chat_result_does_not_replay_and_requires_local_token(api,monkeypatch):
    import voice_loop
    from types import SimpleNamespace
    started=threading.Event()
    release=threading.Event()
    calls=[]
    def process(self,*args,**kwargs):
        calls.append(kwargs["pre_transcript"])
        started.set()
        assert release.wait(2)
        return {"response":"verified","agent":{"outcome":"completed","task_id":"a"*12}}
    monkeypatch.setattr(voice_loop,"VoiceLoop",type("FakeLoop",(),{"process_command":process}))
    monkeypatch.setattr(api.engine,"log_event",lambda *a:None)
    ident="a"*32
    payload={"text":"one request","wait":False,"speak":False}
    headers={"X-Starlight-Request-ID":ident}
    try:
        status,_,ack=api.request("POST","/chat",body=payload,headers=headers)
        assert status==202 and ack["request_id"]==ident and started.wait(1)
        status,_,_=api.request("POST","/chat",body=payload,headers=headers)
        assert status==409 and calls==["one request"]
        url="/chat/result?id="+ident
        status,_,_=api.request("GET",url)
        assert status==403
        auth={"X-Starlight-Control":api.token()}
        status,_,pending=api.request("GET",url,headers=auth)
        assert status==200 and pending["request_state"]=="running"
        status,_,_=api.request("GET",url,headers={**auth,"Origin":"https://evil.example"})
        assert status==403
        release.set()
        deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            _,_,reply=api.request("GET",url,headers=auth)
            if reply["request_state"]=="finished":break
            time.sleep(.01)
        assert reply["result"]["response"]=="verified" and calls==["one request"]
        assert api.request("GET","/chat/result?id="+"b"*32,headers=auth)[2]["request_state"]=="unknown"
    finally:
        release.set()

def test_oversized_result_is_not_represented_as_success(monkeypatch):
    monkeypatch.setattr(chat_receipts,"MAX_RESULT_BYTES",16)
    c=Receipts()
    ident="a"*32
    assert c.reserve(ident)=="accepted"
    c.finish(ident,200,{"response":"x"*100})
    assert c.lookup(ident)=={"request_id":ident,"request_state":"unavailable"}


def test_restart_index_retains_only_metadata_and_fences_duplicates(tmp_path):
    import json,stat
    path=tmp_path/"receipts.json"
    a,b="a"*32,"b"*32
    cache=Receipts(index=path)
    assert cache.reserve(a)=="accepted" and cache.reserve(b)=="accepted"
    cache.finish(b,200,{"status":"ok","response":"PRIVATE OUTPUT","agent":{
        "outcome":"completed","task_id":"c"*12,"other":"SECRET"}})
    assert cache.lookup(b)["result"]["response"]=="PRIVATE OUTPUT"
    assert "PRIVATE" not in path.read_text() and "SECRET" not in path.read_text()
    assert stat.S_IMODE(path.stat().st_mode)==0o600
    restarted=Receipts(index=path)
    assert restarted.lookup(a)["request_state"]=="interrupted"
    assert restarted.reserve(a)=="duplicate"
    assert restarted.reserve(b)=="duplicate"
    assert restarted.lookup(b)=={"request_id":b,"request_state":"finished_metadata",
        "receipt":{"http_status":200,"outcome":"completed","task_id":"c"*12}}
    assert restarted.reserve("d"*32)=="accepted"

def test_failed_admission_index_never_starts_new_command(tmp_path):
    parent=tmp_path/"not-dir"
    parent.write_text("occupied")
    c=Receipts(index=parent/"receipts.json")
    assert c.reserve("a"*32)=="unavailable"
    assert c.lookup("a"*32) is None

def test_corrupt_index_is_preserved_and_fails_closed(tmp_path):
    p=tmp_path/"receipts.json";p.write_text("broken")
    c=Receipts(index=p)
    assert c.reserve("a"*32)=="unavailable"
    assert p.read_text()=="broken"
