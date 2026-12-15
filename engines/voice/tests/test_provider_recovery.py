"""Synthetic routes, real loopback protocols and no live model credentials."""
import json
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler
import time

import pytest

from brain import provider as P, provider_settings as settings, provider_health as health, universal as U
from desktop import access
from test_provider_stream import event, frame, server
from test_universal_agent import Fake, call, final, generate, isolated


@pytest.fixture(autouse=True)
def clean(monkeypatch, isolated):
    monkeypatch.setattr(health, "_ROUTES", OrderedDict())
    monkeypatch.setattr(settings, "_OBSERVATIONS", deque(maxlen=20))
    access.set_mode("system")


def remote():
    return P.Provider("cloud", "http://127.0.0.1:9/v1", "alias", "test-only", context=32768)


def test_window_is_bounded_by_age_route_key_and_sample_count():
    p = remote()
    now = [1.]
    def clock(): return now[0]
    for n in range(40):
        health.record(p, None, n, clock=clock)
    health.record(p, P.ProviderCancelled("cancelled"), 100, clock=clock)
    key = health.route(p)
    view = health.summary(key, clock=clock)
    assert view["samples"] == 32 and view["success_p50_ms"] == 23 and view["success_p95_ms"] == 38
    assert not health.summary(health.identity(p.name,p.base,p.model,"different"),clock=clock)
    assert not health.summary(health.identity(p.name,p.base,"other",p.key),clock=clock)
    assert p.key not in json.dumps(view)
    now[0] += 601
    assert not health.summary(key,clock=clock)


def test_cooldown_expires_and_success_reopens():
    p = remote()
    for n in (0, 1):
        health.record(p, TimeoutError(), 20000, clock=lambda:n)
        assert health.summary(health.route(p),clock=lambda:n)["cooldown_s"] == 45*n
    assert not health.summary(health.route(p),clock=lambda:47)["cooldown_s"]
    health.record(p,P.ProviderError("Provider HTTP 429"),10,clock=lambda:49)
    assert health.summary(health.route(p),clock=lambda:49)["cooldown_s"]
    health.record(p,None,10,clock=lambda:50)
    assert not health.summary(health.route(p),clock=lambda:50)["cooldown_s"]


@pytest.mark.parametrize("mode,capable,expected", [("both",True,"local"),("omni",True,"cloud"),("both",False,"cloud")])
def test_circuit_applies_only_to_eligible_new_tasks(monkeypatch,tmp_path,mode,capable,expected):
    p = remote()
    health.record(p,P.ProviderError("Provider HTTP 429"),10)
    other=Fake(final("local"))
    other.native_tools=capable
    monkeypatch.setattr(P,"configured",lambda name: other if name=="local" else p)
    monkeypatch.setattr(P.Provider,"request",lambda *a,**kw:final("cloud"))
    assert "".join(U.generate("Hi","moonlight",[],tmp_path/"history",mode=mode)) == expected
    assert U.last_meta()["provider"] == expected
    if expected=="local":
        assert U.last_meta()["provider_handoff"]["reason"]=="cloud_cooldown"


@pytest.mark.parametrize("status",[400,401,403,429])
def test_no_retries_for_nontransient_http_or_throttling(monkeypatch,tmp_path,status):
    seen=[]
    def fail(*a,**kw):
        seen.append(True)
        raise P.ProviderError(f"Provider HTTP {status}")
    monkeypatch.setattr(P.Provider,"request",fail)
    with pytest.raises(P.ProviderError):
        generate(monkeypatch,tmp_path,remote())
    assert seen==[True]


def test_discard_incomplete_initial_call_then_accept_fresh_call(monkeypatch,tmp_path):
    bad=call("write_file",{"path":"bad.txt","content":"incomplete"})
    bad["finish_reason"]="length"
    model=Fake(bad,call("write_file",{"path":"good.txt","content":"ok"}),final("Saved"))
    assert generate(monkeypatch,tmp_path,model)=="Saved"
    assert U.last_meta()["tool_calls"]==1 and U.last_meta()["incomplete_retries"]==1
    assert not (U.workspace.root()/"bad.txt").exists()
    assert U.workspace.read("good.txt")["content"]=="ok"


def test_cloud_stream_metrics_do_not_include_text_or_key(monkeypatch,tmp_path,server):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*a): pass
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert body["stream"]
            self.send_response(200)
            self.send_header("Content-Type","text/event-stream")
            self.end_headers()
            for part in (event({"content":"Reply"}), event(finish="stop"),"[DONE]"):
                self.wfile.write(frame(part))
    h=server(Handler)
    p=P.Provider("cloud",f"http://127.0.0.1:{h.server_port}/v1","alias","private-key",32768)
    monkeypatch.setattr(P,"configured",lambda name:p)
    result="".join(U.generate("private input","moonlight",[],tmp_path/"history",mode="omni",stream_transport=True))
    row=settings._OBSERVATIONS[-1]
    assert result=="Reply"
    assert row["transport"]=="stream" and row["request_bytes"]>0 and row["tool_count"]>0
    assert row["first_delta_ms"]>=0 and row["reported_model"]=="test-model"
    assert "private" not in json.dumps(row) and result not in json.dumps(row)


def test_stream_first_delta_deadline_excludes_keepalive_and_role(server):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*a): pass
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type","text/event-stream")
            self.end_headers()
            self.wfile.write(frame(event({"role":"assistant"}))+b":ping\n\n")
            self.wfile.flush()
            time.sleep(.4)
    h=server(Handler)
    p=P.Provider("cloud",f"http://127.0.0.1:{h.server_port}/v1","alias")
    with pytest.raises(P.ProviderError,match="first token timeout"):
        p.request_stream([],[],timeout=2,first_timeout=.05)
    assert settings._OBSERVATIONS[-1]["error"]["code"]=="timeout"


def test_stream_ignored_uses_complete_batch_no_replay(monkeypatch,tmp_path,server):
    seen=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body["stream"])
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.end_headers()
            choice=(call("write_file",{"path":"hello.txt","content":"hello"}) if len(seen)==1
                    else final("Saved."))
            self.wfile.write(json.dumps({"model":"remote","choices":[choice]}).encode())
    h=server(Handler)
    p=P.Provider("cloud",f"http://127.0.0.1:{h.server_port}/v1","alias","",32768)
    monkeypatch.setattr(P,"configured",lambda name:p)
    result="".join(U.generate("Create a file","moonlight",[],tmp_path/"history",mode="omni",stream_transport=True))
    assert result=="Saved." and seen==[True,False]
    assert U.last_meta()["tool_calls"]==1 and U.workspace.read("hello.txt")["content"]=="hello"
    assert settings._OBSERVATIONS[0]["transport"]=="batch"
    assert health.summary(health.route(p))["batch_only_s"]>0


@pytest.mark.parametrize("bad",[[],{},{"choices":[None]},{"choices":[{"message":{"role":"tool"},"finish_reason":"stop"}]},
                                {"choices":[{"message":{"content":"unsafe"}}]},
                                {"choices":[{"message":{"content":{}},"finish_reason":"stop"}]}])
def test_bad_batch_contract_never_accepted(bad):
    with pytest.raises(P.ProviderError):
        P._decode_choice(json.dumps(bad),lambda obj:None,tools=True)


def test_reasoning_deltas_do_not_extend_output_deadline(server):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type","text/event-stream")
            self.end_headers()
            self.wfile.write(frame(event({"role":"assistant"},model="keepalive")))
            self.wfile.write(frame(event({"reasoning_content":"private"},model="upstream")))
            self.wfile.write(frame(event({},model="keepalive")))
            self.wfile.flush()
            time.sleep(.45)
    h=server(Handler)
    p=P.Provider("cloud",f"http://127.0.0.1:{h.server_port}/v1","alias")
    with pytest.raises(P.ProviderError,match="answer or tool timeout"):
        p.request_stream([],[],timeout=2,first_timeout=.1,output_timeout=.14)
    row=settings._OBSERVATIONS[-1]
    assert row["deadline_phase"]=="output" and row["reported_model"]=="upstream"
    assert row["first_reasoning_delta_ms"]>=0 and "private" not in json.dumps(row)


def test_local_model_profile_and_optional_gateway_effort(monkeypatch):
    original=P.Provider("local","http://127.0.0.1:9/v1","moonlight-lfm3-1.7b",llama_cpp=True)
    p=remote()
    monkeypatch.setenv("STARLIGHT_CLOUD_REASONING_EFFORT","low")
    local=json.loads(original._chat_request([],U.CATALOG,True,200).data)
    assert local["temperature"]==.1 and local["top_k"]==50 and "reasoning_effort" not in local
    assert json.loads(p._chat_request([],[],True,100).data)["reasoning_effort"]=="low"
    monkeypatch.delenv("STARLIGHT_CLOUD_REASONING_EFFORT")
    assert "reasoning_effort" not in json.loads(p._chat_request([],[],True,100).data)


def test_combined_length_switch_is_pre_dispatch_only(monkeypatch,tmp_path):
    cloud=remote()
    broken=call("write_file",{"path":"never.txt","content":"not complete"})
    broken["finish_reason"]="length"
    local=Fake(final("Local recovery"))
    local.native_tools=True
    monkeypatch.setattr(P.Provider,"request",lambda *a,**kw:broken)
    monkeypatch.setattr(P,"configured",lambda name:local if name=="local" else cloud)
    assert "".join(U.generate("work","zero_two",[],tmp_path/"history",mode="both"))=="Local recovery"
    assert U.last_meta()["cloud_incomplete"] and not (U.workspace.root()/"never.txt").exists()


def test_incomplete_responses_do_not_reset_route_health_or_claim_success(monkeypatch):
    p=remote()
    def run(*args,**kwargs):
        P._CALL_OBSERVATION.get().update(completion_tokens=1536,reasoning_tokens=1535,request_max_tokens=1536)
        return {"message":{"role":"assistant","content":"","reasoning_content":"private"},
                "finish_reason":"length"}
    monkeypatch.setattr(P.Provider,"_request",run)
    for _ in range(2):
        assert p.request([],[],max_tokens=1536)["finish_reason"]=="length"
    window=health.summary(health.route(p))
    assert window["successes"]==0 and window["cooldown_s"]>0
    assert window["last_outcome"]=="incomplete"
    row=settings._OBSERVATIONS[-1]
    assert not row["ok"] and row["error"]["code"]=="incomplete"
    assert row["reasoning_budget_exhausted"] is True and row["request_max_tokens"]==1536
    assert "private" not in json.dumps(row)


def test_filtered_response_does_not_trigger_availability_circuit(monkeypatch):
    p=remote()
    monkeypatch.setattr(P.Provider,"_request",lambda *a,**kw:
        {"message":{"role":"assistant","content":""},"finish_reason":"content_filter"})
    for _ in range(3):assert p.request([],[])["finish_reason"]=="content_filter"
    view=health.summary(health.route(p))
    assert view["last_outcome"]=="filtered" and view["successes"]==0 and not view["cooldown_s"]
    assert settings._OBSERVATIONS[-1]["error"]["code"]=="filtered"


def test_empty_stop_is_not_success_and_complete_response_recovers(monkeypatch):
    p=remote()
    monkeypatch.setattr(P.Provider,"_request",lambda *a,**kw:
        {"message":{"role":"assistant","content":" "},"finish_reason":"stop"})
    p.request([],[]);p.request([],[])
    assert health.summary(health.route(p))["cooldown_s"]>0
    monkeypatch.setattr(P.Provider,"_request",lambda *a,**kw:final("OK"))
    p.request([],[])
    assert health.summary(health.route(p))["cooldown_s"]==0
    assert settings._OBSERVATIONS[-1]["ok"]


def test_in_turn_cloud_to_local_handoff_rehydrates_quoted_conversation(monkeypatch,tmp_path):
    p=remote()
    local=Fake(final("You suggested Nova."))
    local.native_tools=True
    seen=[]
    history=[{"role":"user","content":"I suggested Nova as the fictional cat name."},
             {"role":"assistant","content":"Nova sounds lovely."}]
    def fail(self,messages,*args,**kwargs):
        seen.append(messages[0]["content"])
        raise P.ProviderError("Provider stream first token timeout")
    monkeypatch.setattr(P.Provider,"request",fail)
    monkeypatch.setattr(P,"configured",lambda name:local if name=="local" else p)
    prompt="And what name did I just suggest for that cat? Answer naturally in one sentence."
    answer="".join(U.generate(prompt,"moonlight",history,tmp_path/"history",mode="both"))
    assert answer=="You suggested Nova."
    assert "Nova" not in seen[0]
    assert "Nova" in local.requests[0][0][0]["content"]
    assert U.last_meta()["provider"]=="local"
    assert "conversation_route" not in U.last_meta()
