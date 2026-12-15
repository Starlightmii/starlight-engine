"""Unit and loopback HTTP-fixture tests; does not contact any real model."""
import dataclasses
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

import pytest

import benchmark_local_llms as B


class FakeResponse(io.BytesIO):
    def __init__(self, data, stream=True):
        super().__init__(data)
        self.headers = {"Content-Type": "text/event-stream" if stream else "application/json"}


def sse(*frames):
    return b"".join(b"data: "+json.dumps(frame).encode()+b"\r\n\r\n" for frame in frames)+b"data: [DONE]\r\n\r\n"


def choice(delta=None, finish=None):
    return {"choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}]}


def test_streamed_output_usage_and_server_timings():
    frames = [choice({"role": "assistant"}), choice({"reasoning_content": "hidden"}),
              choice({"content": "  "}), choice({"content": "17"}), choice(finish="stop"),
              {"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 4},
               "timings": {"predicted_per_second": 20}}]
    values = iter([v/10 for v in range(30)])
    r = B.decode(FakeResponse(sse(*frames)), 0, 10, now=lambda: next(values))
    assert B.strict_text(r,"17")
    assert not B.strict_text(r,"18")
    assert r.decode_method == "llama_server" and r.decode_tps == 20
    assert r.ttfc_s > 0 and r.first_tool_s is None and r.e2e_s >= r.ttfc_s
    assert (r.prompt_tokens, r.completion_tokens)==(11,4)


def test_sse_estimated_rate_and_incomplete_frames():
    frames=[choice({"content":"a"}),choice({"content":"b"}),choice(finish="stop"),
            {"usage":{"completion_tokens":3}}]
    samples=iter(range(30))
    r=B.decode(FakeResponse(sse(*frames)),0,100,now=lambda:next(samples))
    assert r.decode_method=="sse_estimate" and r.decode_tps>0
    with pytest.raises(ValueError,match="before DONE"):
        B.decode(FakeResponse(sse(*frames).split(b"data: [DONE]")[0]),0,100,now=lambda:0)


def test_tool_requires_real_exact_api_call_and_no_trailing_claim():
    first=choice({"tool_calls":[{"index":0,"id":"demo-c1","type":"function",
                         "function":{"name":"stock_","arguments":""}}]})
    second=choice({"tool_calls":[{"index":0,"function":{"name":"lookup","arguments":'{"sku":"R12"}'}}]})
    r=B.decode(FakeResponse(sse(first,second,choice(finish="tool_calls"))),0,10,now=lambda:0)
    assert B.strict_call(r,"stock_lookup",{"sku":"R12"})["id"]=="demo-c1"
    assert not B.strict_call(r,"stock_lookup",{"sku":"r12"})
    assert not B.strict_call(dataclasses.replace(r,content="Result"),"stock_lookup",{"sku":"R12"})
    assert not B.strict_call(dataclasses.replace(r,finish="stop"),"stock_lookup",{"sku":"R12"})
    fn=r.tool_calls[0]["function"]
    fn["arguments"]='{"sku":"R12","sku":"R12"}'
    assert not B.strict_call(r,"stock_lookup",{"sku":"R12"})


def test_nonstreamed_has_e2e_but_no_fake_ttfc():
    wire={"choices":[{"index":0,"finish_reason":"stop","message":{"content":"A"}}],
          "timings":{"predicted_n":4,"predicted_ms":200}}
    r=B.decode(FakeResponse(json.dumps(wire).encode(),False),0,100,now=lambda:3)
    assert B.strict_text(r,"A") and r.ttfc_s is None and r.e2e_s==3
    assert r.decode_tps==20 and r.decode_method=="llama_server"


def test_endpoint_is_loopback_and_redirects_blocked():
    assert B.validate_base("http://127.0.0.1:8081/v1/")=="http://127.0.0.1:8081/v1"
    for x in ("https://127.0.0.1:8081/v1","http://example.com:8081/v1",
              "http://a:b@127.0.0.1:8081/v1", "http://127.0.0.1:8081/v1/foo",
              "http://127.0.0.1/v1", "http://127.0.0.1:8081/v1?q=1"):
        with pytest.raises(ValueError):
            B.validate_base(x)
    assert B.NoRedirect().redirect_request(None,None,302,"",{},"http://example.com") is None


def test_sequence_grade_and_report_against_mock_loopback_server(tmp_path):
    bodies=[]
    answers={prompt:answer for _,_,prompt,answer in B.CASES}
    tools={prompt:(name,args,value) for _,prompt,name,args,_,value in B.TOOL_CASES}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*_): pass
        def send_wire(self, body, content_type="text/event-stream"):
            self.send_response(200)
            self.send_header("Content-Type",content_type)
            self.send_header("Content-Length",str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def do_GET(self):
            if self.path!="/props":
                self.send_error(404); return
            self.send_wire(json.dumps({"total_slots":1,"default_generation_settings":{"n_ctx":8192}}).encode(),"application/json")
        def do_POST(self):
            if self.path!="/v1/chat/completions":
                self.send_error(404); return
            body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            bodies.append(body)
            msgs=body["messages"]
            prompt=msgs[1]["content"]
            if prompt==B.CASES[0][2]:
                self.send_error(503); return
            if prompt==B.CASES[1][2]:
                self.send_wire(sse(choice({"content":"controlled wrong answer"}),choice(finish="stop"))); return
            if prompt==B.TOOL_CASES[-1][1]:
                self.send_wire(sse(choice({"content":"Pretend function call"}),choice(finish="stop"))); return
            if prompt in tools and len(msgs)==2:
                name,args,_=tools[prompt]
                self.send_wire(sse(choice({"tool_calls":[{"index":0,"id":"mock-call","type":"function",
                    "function":{"name":name,"arguments":json.dumps(args)}}]}),choice(finish="tool_calls"))); return
            if prompt in tools:
                assert msgs[-1]["tool_call_id"] == msgs[-2]["tool_calls"][0]["id"] == "mock-call"
                assert body["tool_choice"]=="none" and body["tools"]==list(B.TOOLS)
                content=tools[prompt][2]
            else:
                content=answers.get(prompt,"READY")
            self.send_wire(sse(choice({"content":content}),choice(finish="stop"),
                               {"timings":{"predicted_per_second":17}}))
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        dest=tmp_path/"result.json"
        rpt=B.run(f"http://127.0.0.1:{server.server_port}/v1","fake","minicpm",dest,2,require_context=True)
    finally:
        server.shutdown(); thread.join(2); server.server_close()
    assert json.loads(dest.read_text())==rpt
    agg=rpt["summary"]
    assert rpt["complete"] and rpt["server"]["verified"] and len(rpt["warmup"])==2
    assert agg["n_cases_completed"]==25 and agg["n_cases_passed"]==22
    assert agg["tool_call_passed"]==agg["tool_followup_passed"]==3
    assert agg["transport_errors"]==1 and agg["n_requests"]==28
    assert agg["phases"]["plain_answer"]["e2e_s"]["n"]==20 and agg["phases"]["long_format"]["e2e_s"]["n"]==3
    assert all(body["temperature"]==0 and body["cache_prompt"] is False for body in bodies)
    assert len(bodies)==30 and len({x["seed"] for x in bodies})==30
