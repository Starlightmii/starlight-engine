from engines.voice.tui4 import engine as E
import pytest

def test_chat_passes_unique_request_id_and_retains_it(monkeypatch):
    seen=[]
    def post(path,body,base,*,request_id=None,timeout=None):
        seen.append(request_id)
        return {"status":"accepted","request_id":request_id}
    monkeypatch.setattr(E,"_post",post)
    c=E.EngineClient()
    a=c.chat("one",wait=False)
    b=c.chat("two",wait=False)
    assert a["request_id"]==seen[0] and b["request_id"]==seen[1]
    assert len(seen[0])==32 and seen[0]!=seen[1]

def test_lost_chat_does_not_repeat_post(monkeypatch):
    seen=[]
    def post(path,body,base,*,request_id=None,timeout=None):
        seen.append(request_id)
        raise E.EngineOffline("connection lost")
    monkeypatch.setattr(E,"_post",post)
    with pytest.raises(E.EngineOffline) as err:E.EngineClient().chat("one",wait=False)
    assert len(seen)==1 and err.value.request_id==seen[0]
