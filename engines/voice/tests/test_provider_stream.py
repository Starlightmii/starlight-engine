"""SSE parsing, transport cancellation, and universal-agent safety."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
import pytest
from brain import provider as P,universal as U,self_control as C,workspace as W
from brain.stream_protocol import ChoiceStream,StreamProtocolError

def event(delta=None,finish=None,model="test-model"):
    return {"model":model,"choices":[{"index":0,"delta":delta or {},"finish_reason":finish}]}

def frame(value):
    return ("data: "+(value if isinstance(value,str) else json.dumps(value))+"\n\n").encode()

def feed(s,*values):
    for value in values:
        for line in frame(value).splitlines(keepends=True):s.feed(line)

def tool(name="calculator",args='{"expression":"6*7"}',ident="call1",index=0):
    return {"tool_calls":[{"index":index,"id":ident,"type":"function","function":{"name":name,"arguments":args}}]}

def test_reasoning_and_candidate_text_are_distinct():
    s=ChoiceStream()
    feed(s,event({"role":"assistant","content":None}),event({"reasoning_content":"private"}),event({"content":"Hello. "}),event({"content":"World!"}),event(finish="stop"),"[DONE]")
    c=s.result()
    assert c["message"]["content"]=="Hello. World!"
    assert c["message"]["reasoning_content"]=="private"
    assert "private" not in str(c["stream_metrics"])
    assert c["finish_reason"]=="stop"

def test_fragmented_tool_calls_preserved_in_order():
    s=ChoiceStream(tools=True)
    feed(s,event(tool(args='{"expression":"6')),
         event({"tool_calls":[{"index":0,"function":{"arguments":'*7"}'}}]}),
         event(tool("get_time","{}","call2",1)),event(finish="tool_calls"),"[DONE]")
    calls=s.result()["message"]["tool_calls"]
    assert [c["id"] for c in calls]==["call1","call2"]
    assert json.loads(calls[0]["function"]["arguments"])=={"expression":"6*7"}

@pytest.mark.parametrize("values,tools",[
    ([event({"content":"partial"})],False),
    ([event(finish="stop")],False),
    (["[DONE]"],False),
    ([event(tool()),event(finish="length"),"[DONE]"],True),
    ([event(tool(args="{")),event(finish="tool_calls"),"[DONE]"],True),
    ([event(tool()),event(finish="tool_calls"),"[DONE]"],False),
    ([event(finish="tool_calls"),"[DONE]"],True),
    ([event(tool(index=2)),event(finish="tool_calls"),"[DONE]"],True),
    ([event(tool()),event(tool(ident="call1",index=1)),event(finish="tool_calls"),"[DONE]"],True),
    ([event(finish="stop"),event({"content":"extra"}),"[DONE]"],False),
    (["not-json"],False),
])
def test_invalid_or_incomplete_streams_rejected(values,tools):
    s=ChoiceStream(tools=tools)
    with pytest.raises(StreamProtocolError):
        feed(s,*values)
        s.result()

def test_response_model_checked_before_acceptance():
    p=P.Provider("local","http://127.0.0.1:1/v1","test-model",llama_cpp=True)
    s=ChoiceStream(p.verify_response_model)
    with pytest.raises(P.ProviderError,match="changed models"):
        feed(s,event({"content":"test"},model="other"))

def test_stream_size_bounded(monkeypatch):
    import brain.stream_protocol as S
    monkeypatch.setattr(S,"MAX_BYTES",20)
    with pytest.raises(StreamProtocolError,match="too large"):
        S.ChoiceStream().feed(b"x"*21)

@pytest.fixture
def server():
    servers=[]
    def make(handler):
        http=ThreadingHTTPServer(("127.0.0.1",0),handler)
        http.daemon_threads=True
        t=threading.Thread(target=http.serve_forever,daemon=True)
        t.start();servers.append((http,t))
        return http
    yield make
    for http,t in servers:
        http.shutdown();http.server_close();t.join(2)

def test_http_stream_native_wire_and_cancel(server):
    seen={}
    entered=threading.Event()
    release=threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            seen["body"]=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen["auth"]=self.headers.get("Authorization")
            self.send_response(200);self.send_header("Content-Type","text/event-stream");self.end_headers()
            self.wfile.write(frame(event({"reasoning_content":"hidden"})));self.wfile.flush()
            if seen["body"]["messages"][0]["content"]=="cancel":
                entered.set();release.wait(3)
            try:
                for obj in (event({"content":"Ready."}),event(finish="stop"),"[DONE]"):
                    self.wfile.write(frame(obj));self.wfile.flush()
            except OSError:pass
    http=server(Handler)
    p=P.Provider("local",f"http://127.0.0.1:{http.server_port}/v1","test-model","synthetic",llama_cpp=True)
    assert p.request_stream([{"role":"user","content":"test"}],[])["message"]["content"]=="Ready."
    assert seen["body"]["stream"] is True and seen["auth"]=="Bearer synthetic"
    assert seen["body"]["chat_template_kwargs"]["enable_thinking"]
    cancel=threading.Event()
    def set_cancel():
        if entered.wait(2):cancel.set()
    t=threading.Thread(target=set_cancel,daemon=True);t.start()
    try:
        with P.interruptible(cancel.is_set),pytest.raises(P.ProviderCancelled):
            p.request_stream([{"role":"user","content":"cancel"}],[],timeout=4)
    finally:
        release.set();t.join(2)

@pytest.fixture
def isolated(monkeypatch,tmp_path):
    for k in ("XDG_DATA_HOME","XDG_STATE_HOME","XDG_CONFIG_HOME"):
        monkeypatch.setenv(k,str(tmp_path))
    monkeypatch.setattr(C,"_MODE_CACHE",None)
    monkeypatch.setenv("STARLIGHT_EXPERIMENTAL_PLANS","0")

def test_universal_stream_native_round_trip(monkeypatch,tmp_path,isolated,server):
    received=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            data=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append(data)
            self.send_response(200);self.send_header("Content-Type","text/event-stream");self.end_headers()
            if len(received)==1:
                vals=[event({"reasoning_content":"hidden"}),event(tool()),event(finish="tool_calls"),"[DONE]"]
            else:
                vals=[event({"content":"42"}),event(finish="stop"),"[DONE]"]
            for value in vals:self.wfile.write(frame(value))
    h=server(Handler)
    p=P.Provider("local",f"http://127.0.0.1:{h.server_port}/v1","test-model",llama_cpp=True)
    monkeypatch.setattr(P,"configured",lambda mode:p)
    monkeypatch.setattr(U,"_fit",lambda *a:None)
    answer="".join(U.generate("Calculate", "moonlight",[],tmp_path/"history",mode="local",stream_transport=True))
    assert answer=="42" and U.last_meta()["tool_calls"]==1
    assert U.last_meta()["model_stream"]["requests"]==2
    assert all(r["stream"] for r in received)
    assert json.loads(received[1]["messages"][-1]["content"])["value"]==42
    assert "hidden" not in answer

def test_truncated_batch_never_executes_even_valid_arguments(monkeypatch,tmp_path,isolated):
    class Fake:
        name="local";model="test-model";context=32768;bundled=False
        def request(self,*args):
            return {"message":{"content":"","tool_calls":[{"id":"one","type":"function","function":{"name":"write_file","arguments":'{"path":"bad.txt","content":"no"}'}}]},"finish_reason":"length"}
    monkeypatch.setattr(P,"configured",lambda mode:Fake())
    list(U.generate("Write a file","moonlight",[],tmp_path/"history",mode="local"))
    assert not (W.root()/"bad.txt").exists()
    assert U.last_meta()["tool_calls"]==0

def test_scoped_cancel_poll_restores_nested_context():
    check=lambda:False
    assert P._CANCEL_CHECK.get() is None and P._CANCEL_POLL.get()==.15
    with P.interruptible(check,poll_interval=.03):
        assert P._CANCEL_POLL.get()==.03
        with P.interruptible(lambda:True):
            assert P._CANCEL_POLL.get()==.03
        with P.interruptible(check,poll_interval=.10):
            assert P._CANCEL_POLL.get()==.10
        assert P._CANCEL_CHECK.get() is check and P._CANCEL_POLL.get()==.03
    assert P._CANCEL_CHECK.get() is None and P._CANCEL_POLL.get()==.15
    for value in (True,0,.01,.2,float("nan")):
        with pytest.raises(ValueError):
            with P.interruptible(check,poll_interval=value):pass

def test_fast_stream_poll_cancel_before_done(server):
    entered=threading.Event();release=threading.Event();cancel=threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            data=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert data["stream"] is True and not data.get("tools")
            self.send_response(200);self.send_header("Content-Type","text/event-stream");self.end_headers()
            self.wfile.write(frame(event({"content":"Unfinished."})));self.wfile.flush()
            entered.set();release.wait(2)
            try:self.wfile.write(frame(event(finish="stop"))+frame("[DONE]"));self.wfile.flush()
            except OSError:pass
    h=server(Handler)
    p=P.Provider("local",f"http://127.0.0.1:{h.server_port}/v1","test-model",llama_cpp=True)
    def stop():
        if entered.wait(1):cancel.set()
    thread=threading.Thread(target=stop,daemon=True);thread.start()
    try:
        started=time.monotonic()
        with P.interruptible(cancel.is_set,poll_interval=.03),pytest.raises(P.ProviderCancelled):
            p.request_stream([{"role":"user","content":"test"}],[],timeout=3)
        assert time.monotonic()-started<.6
    finally:release.set();thread.join(1)


def test_structured_stream_schema_without_tool_authority(server):
    seen={}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_POST(self):
            seen.update(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200);self.send_header("Content-Type","text/event-stream");self.end_headers()
            for obj in (event({"content":'{"target":1,"body":"return 0"}'}),event(finish="stop"),"[DONE]"):
                self.wfile.write(frame(obj))
    h=server(Handler)
    p=P.Provider("local",f"http://127.0.0.1:{h.server_port}/v1","test-model",llama_cpp=True)
    schema={"type":"object","properties":{"target":{"type":"integer"}}}
    result=p.request_stream([{"role":"user","content":"test"}],[],response_schema=schema)
    assert seen["response_format"]=={"type":"json_object","schema":schema} and "tools" not in seen
    assert result["finish_reason"]=="stop"
    with pytest.raises(P.ProviderError):
        p.request_stream([{"role":"user","content":"test"}],[],response_schema=schema,candidate=lambda *a:None)
