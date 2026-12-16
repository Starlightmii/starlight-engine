"""Spark template parameters, private exact history and visible-output fences."""
import json
import pytest
from brain import spark_context as C,provider as P,universal as U
from local_inference import final_text

def local():
    return P.Provider("local","http://127.0.0.1:8081/v1","spark-x2.6-4b",llama_cpp=True)

def messages(text):
    return [{"role":"user","content":text}]

@pytest.fixture(autouse=True)
def clean():
    C.clear()
    yield
    C.clear()

def test_actual_template_effort_key_and_off():
    p=local()
    for text,enabled,expected in (("Hello how are you?",True,"low"),("Write a Python script and test it",True,"high"),("Hello",False,"none")):
        req=p._chat_request(messages(text),[],enabled,100)
        payload=json.loads(req.data)
        assert payload["reasoning_effort"]==expected
        kw=payload["chat_template_kwargs"]
        assert kw["enable_thinking"] is enabled
        assert kw.get("reasoning_effort")== (expected if enabled else None)
        assert "thinking_effort" not in kw
    assert C.effort(messages("Hello")+[{"role":"tool","content":"fixture"}],True)=="high"

def test_token_count_and_chat_use_identical_effort(monkeypatch):
    captured=[]
    monkeypatch.setattr(P,"_fetch_json",lambda url,key,payload,timeout:(captured.append(payload) or {"input_tokens":10}))
    p=local();m=messages("How are you?")
    assert p.count_input_tokens(m,[],True)==10
    req=json.loads(p._chat_request(m,[],True,100).data)
    assert captured[0]["reasoning_effort"]==req["reasoning_effort"]=="low"
    assert captured[0]["chat_template_kwargs"]==req["chat_template_kwargs"]

def test_exact_prior_preserved_without_public_reasoning(tmp_path):
    p=local();path=tmp_path/"history"
    msg={"role":"assistant","content":"Hello!","reasoning_content":"synthetic private fixture"}
    C.stage(p,path,"zero_two","Hi",msg,"Hello!")
    assert C.commit(path,"zero_two","Hi","Hello!",[])
    history=messages("Hi")+[{"role":"assistant","content":"Hello!"}]
    prior=C.prior(p,path,"zero_two",history,"How are you?")
    assert prior==[{"role":"user","content":"Hi"},msg]
    assert "reasoning_content" not in history[-1]
    cloud=P.Provider("cloud","http://127.0.0.1:8081/v1","spark-x2.6-4b",llama_cpp=True)
    assert C.prior(cloud,path,"zero_two",history,"Hi")==[]
    assert C.prior(p,path,"moonlight",history,"Hi")==[]
    # A fresh destructive request still receives the earlier exchange as
    # quoted context; the latest message alone authorizes any action.
    assert C.prior(p,path,"zero_two",history,"Delete old files")==prior
    assert C.prior(p,path,"zero_two",[],"Hi")==[]
    # A false / stale completion never adds a record.
    C.stage(p,path,"zero_two","Bye",msg,"Hello!")
    assert not C.commit(path,"zero_two","Bye","Something else",history)
    C.clear(path,"zero_two")
    assert C.prior(p,path,"zero_two",history,"Hi")==[]

def test_forced_effort_overrides_foreground_classifier():
    p=local()
    with C.force_effort("high"):
        payload=json.loads(p._chat_request(messages("Hello how are you?"),[],True,100).data)
        assert payload["reasoning_effort"]=="high"
        assert payload["chat_template_kwargs"]["reasoning_effort"]=="high"
    with C.force_effort("low"):
        payload=json.loads(p._chat_request(messages("Explain how to debug this algorithm"),[],True,100).data)
        assert payload["reasoning_effort"]=="low"

def test_prompt_reasoning_agrees_with_spark_effort():
    from brain import prompt
    for text in ("hello","How are you?","What is the capital of France?",
                 "Write a Python script and test it","Explain how to debug the engine"):
        assert prompt.reasoning_for(text,True)==(C.effort(messages(text),True)=="high")

def test_exact_prior_retains_reasoning_with_bounded_window(tmp_path):
    p=local();path=tmp_path/"history"
    history=[]
    for i in range(3):
        msg={"role":"assistant","content":f"answer {i}","reasoning_content":f"private reasoning {i}"}
        C.stage(p,path,"zero_two",f"question {i}",msg,f"answer {i}")
        assert C.commit(path,"zero_two",f"question {i}",f"answer {i}",history)
        history.extend([{"role":"user","content":f"question {i}"},{"role":"assistant","content":f"answer {i}"}])
    prior=C.prior(p,path,"zero_two",history,"How are you?")
    assert len(prior)==6
    assert all("reasoning_content" in m for m in prior if m["role"]=="assistant")
    built=U.messages_for("How are you?","zero_two",[],path,True,False,spark_history=prior)
    assert built[1:7]==prior
    assert built[0]["role"]=="system" and built[-1]=={"role":"user","content":"How are you?"}

def test_long_history_window_keeps_exact_reasoning_prefix(tmp_path):
    from brain import prompt
    p=local();path=tmp_path/"history"
    committed=[]
    for i in range(3):
        msg={"role":"assistant","content":f"answer {i}","reasoning_content":f"private reasoning {i}"}
        C.stage(p,path,"moonlight",f"question {i}",msg,f"answer {i}")
        assert C.commit(path,"moonlight",f"question {i}",f"answer {i}",committed)
        committed.extend([{"role":"user","content":f"question {i}"},
                          {"role":"assistant","content":f"answer {i}"}])
    old=[]
    for i in range(20):
        old.extend([{"role":"user","content":f"old user {i} "+"x"*300},
                    {"role":"assistant","content":f"old assistant {i} "+"y"*300}])
    history=old+committed
    # The legacy prompt window is bounded to 12 messages / 4200 chars.
    packed=prompt.build("How are you?","moonlight",history,path)
    retained=packed[1:-1]
    assert len(retained)<=12 and len(retained)%2==0
    assert sum(len(m["content"]) for m in retained)<=4200
    assert packed[0]["content"].startswith(prompt._static_system("moonlight"))
    # Spark exact-prefix replay retains complete pairs with private reasoning
    # and is byte-identical across calls, so llama.cpp can match the KV prefix.
    prior=C.prior(p,path,"moonlight",history,"How are you?")
    assert len(prior)==6
    assert all("reasoning_content" in m for m in prior if m["role"]=="assistant")
    first=U.messages_for("How are you?","moonlight",history,path,True,False,spark_history=prior)
    second=U.messages_for("How are you?","moonlight",history,path,True,False,spark_history=prior)
    assert first==second
    assert first[1:7]==prior and first[-1]=={"role":"user","content":"How are you?"}

def test_prompt_contains_exact_messages_only_local(tmp_path,monkeypatch):
    path=tmp_path/"history"
    m=[{"role":"user","content":"Hello"},{"role":"assistant","content":"Hi!","reasoning_content":"synthetic private fixture"}]
    local_prompt=U.messages_for("How are you?","zero_two",[],path,True,False,spark_history=m)
    assert local_prompt[-3:-1]==m
    cloud_prompt=U.messages_for("How are you?","zero_two",[],path,True,True,spark_history=m)
    assert "synthetic private fixture" not in json.dumps(cloud_prompt)
    assert final_text("<think>private</think>Visible answer.")=="Visible answer."


def test_math_effort_and_complete_agent_history(monkeypatch,tmp_path):
    from brain import self_control as S
    from types import SimpleNamespace
    from brain import task_runtime
    for k in ("XDG_DATA_HOME","XDG_STATE_HOME","XDG_CONFIG_HOME"):
        monkeypatch.setenv(k,str(tmp_path))
    monkeypatch.setenv("STARLIGHT_AGENT_MODE","universal")
    monkeypatch.setattr(S,"_MODE_CACHE",None)
    assert C.effort(messages("A shop sells 37.5 percent of 432 bolts. How many remain?"),True)=="high"
    calls=[]
    class Transport:
        name="local"
        model="spark-x2.6-4b"
        base="http://127.0.0.1:8081/v1"
        llama_cpp=True
        bundled=False
        context=32768
        native_tools=False
        def request(self,messages,schemas,*args):
            calls.append(json.loads(json.dumps(messages)))
            text="Hello!" if len(calls)==1 else "Doing well."
            return {"message":{"role":"assistant","content":text,"reasoning_content":"fixture-only private reasoning"},"finish_reason":"stop"}
    p=Transport()
    monkeypatch.setattr(P,"configured",lambda mode:p)
    history=[];path=tmp_path/"synthetic-history"
    answer="".join(U.generate("Hello","zero_two",history,path,mode="local"))
    assert answer=="Hello!" and U.last_meta()["outcome"]=="completed"
    assert C.commit(path,"zero_two","Hello",answer,history)
    history.extend([{"role":"user","content":"Hello"},{"role":"assistant","content":answer}])
    answer2="".join(U.generate("How are you?","zero_two",history,path,mode="local"))
    assert answer2=="Doing well." and U.last_meta()["spark_prefix_pairs"]==1
    assert calls[-1][-2]["reasoning_content"]=="fixture-only private reasoning"
    assert "fixture-only private reasoning" not in answer2
    assert "fixture-only private reasoning" not in json.dumps(U.last_meta())
