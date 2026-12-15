import pytest
import local_inference as L
import json

def event(content=None,finish=None,reasoning=None):
    return ("data: "+json.dumps({"choices":[{"delta":{"content":content,"reasoning_content":reasoning},"finish_reason":finish}]})+"\n").encode()

def test_sse_only_content_and_terminal_event():
    assert list(L.iter_content([b": ping\n",event(reasoning="hidden"),event("Hello"),event(" world"),event(finish="stop")]))==["Hello"," world"]

def test_truncated_stream_is_error():
    with pytest.raises(L.LocalInferenceError,match="closed"):
        list(L.iter_content([event("partial")]))

def test_no_replay_after_output(monkeypatch):
    class Response:
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def __iter__(self): return iter([event("partial")])
    calls=[]
    monkeypatch.setattr(L,"prepare",lambda *a,**k:{})
    monkeypatch.setattr(L,"_request",lambda *a,**k:(calls.append(1) or Response()))
    out=L.stream("http://localhost/v1/chat/completions",[])
    assert next(out)=="partial"
    with pytest.raises(L.LocalInferenceError,match="interrupted"):
        next(out)
    assert len(calls)==1

def test_budget_removes_old_pairs_and_keeps_new_user(monkeypatch):
    from brain.provider import Provider
    monkeypatch.setattr(L,"selected",lambda url:Provider("local","http://localhost/v1","discovered-id",context=512,llama_cpp=True))
    monkeypatch.setattr(L,"context_size",lambda url:512)
    monkeypatch.setattr(L,"count_tokens",lambda url,msgs,thinking=False:sum(len(m["content"]) for m in msgs))
    msgs=[{"role":"system","content":"S"*100},{"role":"user","content":"U"*180},{"role":"assistant","content":"A"*180},{"role":"user","content":"new"}]
    result=L.prepare("url",msgs,50)
    assert result["messages"]==[msgs[0],msgs[-1]]
    assert len(msgs)==4

def test_current_prompt_too_large_is_not_silently_truncated(monkeypatch):
    monkeypatch.setattr(L,"context_size",lambda url:512)
    monkeypatch.setattr(L,"count_tokens",lambda url,msgs,thinking=False:1000)
    with pytest.raises(L.ContextOverflow):
        L.prepare("url",[{"role":"system","content":"system"},{"role":"user","content":"long input"}],50)
