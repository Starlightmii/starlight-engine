"""Local model detection integration: real HTTP, no real model downloads."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from brain import model_discovery as D, provider as P
import llm_endpoints as E


@pytest.fixture
def server(monkeypatch, tmp_path):
    state = {"id": "first-model", "file": "first.Q4_K_M.gguf", "ctx": 8192,
             "models": None, "tools": True, "offline": False, "calls": [], "props": True}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def respond(self,value,code=200):
            body=json.dumps(value).encode()
            self.send_response(code)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers();self.wfile.write(body)
        def do_GET(self):
            state["calls"].append((self.path,self.headers.get("Authorization"),None))
            if state["offline"]:
                self.respond({"error":"offline"},503);return
            if self.path=="/api/v1/models":
                ids=state["models"] if state["models"] is not None else [state["id"]]
                self.respond({"data":[{"id":i,"owned_by":"llamacpp","meta":{"n_ctx":state["ctx"],"n_ctx_train":131072,"ftype":"Q4_K - Medium"}} for i in ids]})
            elif self.path=="/api/props" and state["props"]:
                self.respond({"model_alias":state["id"],"model_path":"/private/models/"+state["file"],"default_generation_settings":{"n_ctx":state["ctx"]},"chat_template_caps":{"supports_tools":state["tools"]}})
            else:self.respond({},404)
        def do_POST(self):
            data=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["calls"].append((self.path,self.headers.get("Authorization"),data))
            if self.path.endswith("/input_tokens"):
                self.respond({"input_tokens":42});return
            self.respond({"model":state.get("response_model",data["model"]),"choices":[{"message":{"content":data["model"]},"finish_reason":"stop"}]})
    srv=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    t=threading.Thread(target=srv.serve_forever,daemon=True);t.start()
    base=f"http://127.0.0.1:{srv.server_port}/api/v1"
    monkeypatch.setattr(E,"STATE_FILE",str(tmp_path/"endpoints.json"))
    monkeypatch.setattr(E,"_runtime",{})
    monkeypatch.setattr(P,"_keys",lambda:{base:"fake-test-key"})
    E.set_llm_config(local_url=base)
    try:yield state,base
    finally:srv.shutdown();srv.server_close();t.join()


def test_model_changes_on_same_url_and_request_uses_new_id(server):
    state,base=server
    a=P.configured("local")
    assert a.model=="first-model" and a.context==8192 and a.llama_cpp
    assert a.display_model=="first.Q4_K_M"
    state.update(id="second-model",file="second.gguf",ctx=16384)
    b=P.configured("local")
    assert b.model=="second-model" and b.context==16384
    assert a.model=="first-model"  # provider frozen for the old turn
    assert b.count_input_tokens([{"role":"user","content":"test"}],[],False)==42
    assert b.request([{"role":"user","content":"test"}],[],False)["message"]["content"]=="second-model"
    assert all(auth=="Bearer fake-test-key" for _,auth,_ in state["calls"])
    payloads=[body for _,_,body in state["calls"] if body is not None]
    assert all(body["model"]=="second-model" for body in payloads)
    status=P.local_status()
    assert status["model"]=="second-model" and status["context"]==16384
    assert "/private/models/" not in json.dumps(status)
    assert "fake-test-key" not in json.dumps(status)


def test_same_alias_replaced_weights_refresh_display(server):
    state,_=server
    assert P.configured("local").display_model=="first.Q4_K_M"
    state["file"]="new-weights.gguf"
    p=P.configured("local")
    assert p.model=="first-model" and p.display_model=="new-weights"


def test_single_model_ignores_stale_selection_and_url_change_resets_preference(server):
    state,base=server
    E.set_llm_config(local_model="stale-id")
    assert P.configured("local").model=="first-model"
    E.set_llm_config(local_url=base+"/different")
    assert E.get_llm_config()["local_model"]=="auto"


def test_multiple_models_needs_selection_when_no_active_alias(server):
    state,_=server
    state.update(models=["one","two"],props=False)
    with pytest.raises(P.ProviderError,match="Multiple models"):
        P.configured("local")
    assert P.local_status()["models"]==["one","two"]
    E.set_llm_config(local_model="two")
    assert P.configured("local").model=="two"
    E.set_llm_config(local_model="missing")
    with pytest.raises(P.ProviderError,match="not advertised"):
        P.configured("local")


def test_server_active_alias_used_for_auto_and_explicit_choice_supported(server):
    state,_=server
    state["models"]=["one","first-model"]
    assert P.configured("local").model=="first-model"
    E.set_llm_config(local_model="one")
    assert P.configured("local").model=="one"


def test_unavailable_endpoint_never_reuses_stale_model(server):
    state,_=server
    P.configured("local")
    state["offline"]=True
    with pytest.raises(P.ProviderError,match="503"):
        P.configured("local")
    status=P.local_status()
    assert status["state"]=="unavailable" and status.get("model") is None


def test_poll_refresh_detects_new_model_without_chat(server,monkeypatch):
    state,_=server
    P.configured("local")
    monkeypatch.setattr(D,"POLL_SECONDS",0)
    state.update(id="changed-without-chat",file="changed.gguf")
    until=time.monotonic()+3
    while time.monotonic()<until:
        status=P.local_status()
        if status.get("model")=="changed-without-chat":break
        time.sleep(.02)
    assert status["model"]=="changed-without-chat"
    # Wait for the single background probe before the fixture closes.
    until=time.monotonic()+3
    while D._INFLIGHT is not None and time.monotonic()<until:time.sleep(.02)


def test_tools_capability_and_context_reported(server):
    state,_=server
    state.update(tools=False,ctx=4096)
    p=P.configured("local")
    assert p.native_tools is False and p.context==4096
    assert P.local_status()["native_tools"] is False


def test_api_url_normalizes_models_and_chat_endpoint():
    assert P.base_url("http://localhost:8081")=="http://localhost:8081/v1"
    assert P.base_url("http://localhost:8081/v1/models")=="http://localhost:8081/v1"
    assert P.base_url("http://localhost:8081/v1/chat/completions")=="http://localhost:8081/v1"


def test_legacy_generation_uses_discovered_identity_and_auth(server):
    import local_inference as L
    state,base=server
    q=[{"role":"user","content":"test"}]
    assert L.complete(base+"/chat/completions",q)=="first-model"
    state.update(id="new-local-model",file="different.gguf",ctx=4096)
    assert L.complete(base+"/chat/completions",q)=="new-local-model"
    generation=[(auth,body) for path,auth,body in state["calls"] if path.endswith("/chat/completions")]
    assert [body["model"] for _,body in generation]==["first-model","new-local-model"]
    assert all(auth=="Bearer fake-test-key" for auth,_ in generation)


def test_legacy_turn_keeps_one_resolved_model_across_calls(server):
    import local_inference as L
    state,base=server
    url=base+"/chat/completions"
    q=[{"role":"user","content":"test"}]
    with L.session(url):
        first=L.prepare(url,q)
        state.update(id="second-model",file="second.gguf",ctx=4096)
        assert L.prepare(url,q)["model"]==first["model"]=="first-model"
        assert L.context_size(url)==8192
    assert L.prepare(url,q)["model"]=="second-model"


def test_new_model_response_is_not_accepted_under_old_id(server):
    import local_inference as L
    state,base=server
    p=P.configured("local")
    state["response_model"]="unexpected-new-id"
    q=[{"role":"user","content":"test"}]
    with pytest.raises(P.ProviderError,match="changed models"):
        p.request(q,[],False)
    with pytest.raises(L.LocalInferenceError,match="changed models"):
        L.complete(base+"/chat/completions",q)


def test_external_endpoint_offline_does_not_start_bundled_service(server,monkeypatch):
    import realtime_voice as R
    state,_=server
    state["offline"]=True
    monkeypatch.setattr(R.subprocess,"run",lambda *a,**k:pytest.fail("Must not start another server"))
    assert not R._ensure_local_llm_running()


def test_activity_uses_frozen_model_even_after_catalog_refresh(server):
    from brain import activity
    state,_=server
    old=P.configured("local")
    with activity.task("moonlight","model switch test"):
        activity.bind_provider(old)
        state.update(id="new-model",file="new.gguf")
        assert P.configured("local").model=="new-model"
        row=activity.snapshot()["active"][-1]
        assert row["model"]=="first-model" and row["display_model"]=="first.Q4_K_M"
