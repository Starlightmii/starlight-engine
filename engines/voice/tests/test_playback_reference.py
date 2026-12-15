import playback_reference as R
import numpy as np
from types import SimpleNamespace

def stream(index=1,**props):
    p={"application.name":R.CLIENT,"media.name":R.STREAM,"application.process.id":"10"}
    p.update(props)
    return {"index":index,"sink":2,"corked":False,"properties":p}

def test_reference_selects_only_exact_owned_stream():
    sinks=[{"index":2,"monitor_source":"test.monitor"}]
    identity=lambda p:"start" if p=="10" else None
    assert R.select_stream([stream()],sinks,identity)==(1,"test.monitor","10","start")
    assert R.select_stream([stream(**{"media.name":"other"})],sinks,identity) is None
    assert R.select_stream([stream(**{"application.process.id":"999"})],sinks,identity) is None
    assert R.select_stream([stream(),stream(3)],sinks,identity) is None
    assert R.select_stream([stream()],[],identity) is None
    assert R.select_stream([stream()],[{"index":2,"monitor_source":"microphone"}],identity) is None

def test_no_capture_spawn_while_inactive(monkeypatch):
    r=R.PlaybackReference(lambda x:None,lambda:None,lambda:False)
    def no(*a,**k):raise AssertionError("spawned while inactive")
    monkeypatch.setattr(R,"_list",no)
    r.start()
    r.stop()
    assert r.stats()["frames"]==0
    assert r.stats()["state"]=="stopped"
