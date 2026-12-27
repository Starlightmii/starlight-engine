import json,os,threading
from http.server import BaseHTTPRequestHandler,HTTPServer
from pathlib import Path
import pytest
from brain import universal as U,provider as P,workspace as W,self_control as C
import voice_loop as V

@pytest.fixture(autouse=True)
def isolated(monkeypatch,tmp_path):
    for k in ("XDG_DATA_HOME","XDG_STATE_HOME","XDG_CONFIG_HOME"):
        monkeypatch.setenv(k,str(tmp_path))
    monkeypatch.setenv("STARLIGHT_AGENT_MODE","universal")
    monkeypatch.setattr(C,"_MODE_CACHE",None)
    monkeypatch.setattr(V,"tts_stop",lambda *a,**k:None)
    monkeypatch.setattr(V,"tts_cancel_playback",lambda *a,**k:None)

def call(name,args,id="one"):
    return {"message":{"content":"","tool_calls":[{"id":id,"type":"function","function":{"name":name,"arguments":json.dumps(args)}}]},"finish_reason":"tool_calls"}

def final(text):
    return {"message":{"content":text},"finish_reason":"stop"}

class Fake:
    bundled=False
    name="local"
    model="fake"
    context=32768
    def __init__(self,*answers):self.answers=iter(answers);self.requests=[]
    def request(self,messages,schemas,*a):
        self.requests.append((json.loads(json.dumps(messages)),schemas))
        return next(self.answers)

def generate(monkeypatch,tmp_path,p,text="hello",speaker="starlight"):
    monkeypatch.setattr(P,"configured",lambda mode:p)
    return "".join(U.generate(text,"moonlight",[],tmp_path/"history",speaker=speaker,mode="local"))

def test_every_awake_turn_reaches_model(monkeypatch,tmp_path):
    p=Fake(final("Hello!"))
    assert generate(monkeypatch,tmp_path,p)=="Hello!"
    assert p.requests[0][0][-1]["content"]=="hello"
    expected={s["function"]["name"] for s in U.CATALOG}
    if not U.experimental_plans():expected.discard("task_plan")
    assert {s["function"]["name"] for s in p.requests[0][1]}==expected

def test_native_tool_result_is_returned_to_model(monkeypatch,tmp_path):
    p=Fake(call("calculator",{"expression":"17*23"}),final("391"))
    assert generate(monkeypatch,tmp_path,p,"calculate seventeen times twenty-three")=="391"
    assert json.loads(p.requests[1][0][-1]["content"])["value"]==391
    assert U.last_meta()["tool_calls"]==1

def test_native_workspace_rounds(monkeypatch,tmp_path):
    p=Fake(call("write_file",{"path":"demo.txt","content":"test"},"a"),
           call("edit_file",{"path":"demo.txt","old":"test","new":"verified"},"b"),
           call("read_file",{"path":"demo.txt"},"c"),final("Verified."))
    assert generate(monkeypatch,tmp_path,p,"create and inspect a file")=="Verified."
    assert W.read("demo.txt")["content"]=="verified"
    assert U.last_meta()["tool_calls"]==3

def test_awake_mode_commands_bypass_model(monkeypatch,tmp_path):
    p=Fake(final("model must not be called"))
    answer=generate(monkeypatch,tmp_path,p,"I said mute yourself")
    assert answer=="Sleeping. VAD and ASR remain on for wake requests."
    assert C.sleeping() and U.last_meta()["sleep"]
    assert U.last_meta()["provider"]=="local_control"
    assert len(p.requests)==0
    answer=generate(monkeypatch,tmp_path,p,"Moonlight wake up")
    assert "I'm here" in answer
    assert not C.sleeping() and len(p.requests)==0

def test_native_sleep_tool_still_handles_indirect_request(monkeypatch,tmp_path):
    p=Fake(call("assistant",{"action":"sleep"}))
    assert generate(monkeypatch,tmp_path,p,"I could use a little quiet time.")==""
    assert C.sleeping() and U.last_meta()["sleep"]
    assert len(p.requests)==1

def test_untrusted_speaker_no_tools(monkeypatch,tmp_path):
    p=Fake(final("Hello"))
    assert generate(monkeypatch,tmp_path,p,speaker="other")=="Hello"
    assert p.requests[0][1]==[]

def test_invalid_tool_does_not_execute(monkeypatch,tmp_path):
    p=Fake(call("unknown",{}))
    with pytest.raises(P.ProviderError):generate(monkeypatch,tmp_path,p)

def test_duplicate_tool_not_executed_twice(monkeypatch,tmp_path):
    p=Fake(call("write_file",{"path":"a","content":"x"},"a"),
           call("write_file",{"path":"a","content":"x"},"b"),final("Created once."))
    assert generate(monkeypatch,tmp_path,p)
    assert W.read("a")["content"]=="x"
    assert U.last_meta()["tool_calls"]==1
    assert U.last_meta()["reused_results"]==1
    assert p.requests[-1][1]==[]
    assert "Duplicate" in p.requests[-1][0][0]["content"]
    assert U.last_meta()["outcome"]=="partial"

def test_workspace_boundaries(tmp_path):
    with pytest.raises(ValueError):W.read("/etc/passwd")
    with pytest.raises(ValueError):W.write("../outside","no")
    (W.root()/"link").symlink_to("/etc/passwd")
    with pytest.raises(ValueError):W.read("link")
    assert W.write("a/b.txt","hello")["written"]==5
    assert W.edit("a/b.txt","hello","world")["edited"]
    assert W.read("a/b.txt")["content"]=="world"

def test_real_sandbox():
    if not Path("/usr/bin/bwrap").exists():pytest.skip("bubblewrap missing")
    assert W.shell("printf 'sandbox' > sample.txt; cat sample.txt")["output"]=="sandbox"
    assert W.read("sample.txt")["content"]=="sandbox"
    assert W.shell("test ! -e /home/starlight && test ! -e /root && test ! -e /run/user")["returncode"]==0

def test_provider_credentials_and_native_wire():
    seen={}
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["path"]=self.path
            seen["auth"]=self.headers.get("Authorization")
            seen["body"]=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            data=json.dumps({"choices":[final("ready")]}).encode()
            self.send_response(200);self.send_header("Content-Type","application/json");self.end_headers();self.wfile.write(data)
        def log_message(self,*a):pass
    server=HTTPServer(("127.0.0.1",0),Handler)
    t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
    try:
        base=f"http://127.0.0.1:{server.server_port}/v1"
        P._save_key(base,"synthetic-test-key")
        assert P._keys()[base]=="synthetic-test-key"
        assert P._key_path().stat().st_mode&0o077==0
        assert not P._keys().get(base+"/different")
        p=P.Provider("cloud",base,"custom-test",P._keys()[base])
        assert p.request([{"role":"user","content":"test"}],U.CATALOG,True)["message"]["content"]=="ready"
        assert seen["auth"]=="Bearer synthetic-test-key"
        assert seen["body"]["model"]=="custom-test"
        assert "chat_template_kwargs" not in seen["body"] and seen["body"]["tools"]
        assert "synthetic-test-key" not in json.dumps(seen["body"])
        assert "synthetic-test-key" not in repr(p)
    finally:
        server.shutdown();server.server_close();t.join()
    with pytest.raises(ValueError):P.base_url("http://remote.example/v1")
    with pytest.raises(ValueError):P.base_url("https://user:secret@example.com/v1")
    assert P.base_url("https://example.com/v1/chat/completions")=="https://example.com/v1"

def test_awake_greeting_still_converses_normally(monkeypatch,tmp_path):
    p=Fake(final("Good morning!"))
    assert generate(monkeypatch,tmp_path,p,"good morning Moonlight")=="Good morning!"
    assert not C.sleeping() and len(p.requests)==1

@pytest.mark.parametrize("text,typed",[
    ("sleep",True),("Go to sleep",False),("Keep quiet",False),
    ("I said mute yourself",False),("I said I should sleep",False),
])
def test_full_voice_loop_self_control_bypasses_model(monkeypatch,tmp_path,text,typed):
    import numpy as np
    p=Fake(final("model must not be called"))
    monkeypatch.setattr(P,"configured",lambda mode:p)
    monkeypatch.setattr(V,"CONVO_LOG_PATH",str(tmp_path/"conversation.jsonl"))
    monkeypatch.setattr(V,"is_self_echo",lambda *a:False)
    result=V.VoiceLoop().process_command(np.zeros(1600,dtype=np.int16),"moonlight",
               pre_transcript=text,text_input=typed,speak=False,speaker="starlight")
    assert result.get("intent")=="self_sleep" and C.sleeping()
    assert result["agent"]["tool_calls"]==0 and result["agent"]["sleep"] is True
    assert len(p.requests)==0
    assert result["response"]=="Sleeping. VAD and ASR remain on for wake requests."

def test_full_voice_loop_greeting_wakes_from_sleep_locally(monkeypatch,tmp_path):
    import numpy as np
    p=Fake(final("model must not be called"))
    monkeypatch.setattr(P,"configured",lambda mode:p)
    monkeypatch.setattr(V,"CONVO_LOG_PATH",str(tmp_path/"conversation.jsonl"))
    assert C.dispatch("sleep","moonlight","starlight").kind=="sleep"
    result=V.VoiceLoop().process_command(np.zeros(1600,dtype=np.int16),"moonlight",
               pre_transcript="good morning Moonlight",text_input=False,speak=False,speaker="starlight")
    assert result.get("intent")=="self_wake" and not C.sleeping()
    assert result["agent"]["tool_calls"]==0 and len(p.requests)==0

def test_full_voice_loop_awake_wake_command_is_local(monkeypatch,tmp_path):
    import numpy as np
    p=Fake(final("model must not be called"))
    monkeypatch.setattr(P,"configured",lambda mode:p)
    monkeypatch.setattr(V,"CONVO_LOG_PATH",str(tmp_path/"conversation.jsonl"))
    monkeypatch.setattr(V,"is_self_echo",lambda *a:False)
    result=V.VoiceLoop().process_command(np.zeros(1600,dtype=np.int16),"zero_two",
               pre_transcript="wake up Moonlight",text_input=False,speak=False,speaker="starlight")
    assert result.get("intent")=="self_wake" and not C.sleeping()
    assert result["persona"]=="moonlight"
    assert result["agent"]["tool_calls"]==0 and result["agent"]["provider"]=="local_control"
    assert len(p.requests)==0

def test_completed_operation_survives_truncated_final(monkeypatch,tmp_path):
    truncated={"message":{"content":"I did..."}, "finish_reason":"length"}
    p=Fake(call("write_file",{"path":"report.txt","content":"verified"}),truncated,final("I created report.txt."))
    assert generate(monkeypatch,tmp_path,p,"create a report")=="I created report.txt."
    assert W.read("report.txt")["content"]=="verified"
    assert U.last_meta()["tool_calls"]==1
    assert p.requests[-1][1]==[]

def test_provider_failure_after_launch_keeps_actual_receipt(monkeypatch,tmp_path):
    from desktop import applications as A
    monkeypatch.setattr(A,"launch",lambda name:{"application":"VLC media player","desktop_id":"vlc","status":"opened","window_verified":True})
    p=Fake(call("launch_app",{"application":"vlc"}),final(""))
    answer=generate(monkeypatch,tmp_path,p,"open VLC")
    assert "VLC media player is open" in answer
    assert U.last_meta()["desktop_result"]["window_verified"]
    assert U.last_meta()["tool_calls"]==1
    assert U.last_meta()["outcome"]=="partial"

def test_context_pressure_after_tool_preserves_result(monkeypatch,tmp_path):
    p=Fake(call("write_file",{"path":"result","content":"saved"}),final("Saved."))
    original=U._fit
    def fit(provider,messages,schemas,reasoning,budget):
        if schemas and any(m.get("role")=="tool" for m in messages):
            raise U.L.ContextOverflow("forced context limit")
        return original(provider,messages,schemas,reasoning,budget)
    monkeypatch.setattr(U,"_fit",fit)
    assert generate(monkeypatch,tmp_path,p,"write result")=="Saved."
    assert U.last_meta()["tool_calls"]==1
    assert p.requests[-1][1]==[]

def test_cancelled_before_tool_no_side_effect(monkeypatch,tmp_path):
    p=Fake(call("write_file",{"path":"never-created","content":"x"}))
    checked=[0]
    def cancelled():
        checked[0]+=1
        return checked[0]>=2
    with U.progress_context(None,cancelled):
        assert generate(monkeypatch,tmp_path,p)==""
    assert not (W.root()/"never-created").exists()
    assert U.last_meta()["outcome"]=="cancelled"

def test_progress_is_not_final_answer(monkeypatch,tmp_path):
    p=Fake(call("calculator",{"expression":"6*7"}),final("42"))
    original=p.request
    clock=[100.]
    def request(*a):
        clock[0]+=5
        return original(*a)
    monkeypatch.setattr(p,"request",request)
    monkeypatch.setattr(U.time,"monotonic",lambda:clock[0])
    notices=[]
    with U.progress_context(notices.append,lambda:False):
        assert generate(monkeypatch,tmp_path,p,"calculate")=="42"
    assert notices==[]

def test_host_approval_ends_turn_without_other_actions(monkeypatch,tmp_path):
    from desktop import terminal
    p=Fake({"finish_reason":"tool_calls","message":{"tool_calls":[
        call("host_command",{"command":"echo test"},"approval")["message"]["tool_calls"][0],
        call("write_file",{"path":"must-not-run","content":"x"},"extra")["message"]["tool_calls"][0]]}})
    answer=generate(monkeypatch,tmp_path,p,"prepare a host command")
    assert "not executed" in answer and "approve" in answer
    assert len(terminal.pending())==1
    assert not (W.root()/"must-not-run").exists()
    assert U.last_meta()["outcome"]=="approval"

def test_missing_app_reports_observed_failure_not_capability_denial(monkeypatch,tmp_path):
    from desktop import applications as A
    monkeypatch.setattr(A,"installed",lambda:[])
    p=Fake(call("find_apps",{"application":"clock"}),final("I have no application opening tools."))
    answer=generate(monkeypatch,tmp_path,p,"open clock")
    assert answer=="No matching system-installed graphical application was found for clock."
    assert U.last_meta()["outcome"]=="error"
    assert U.last_meta()["tool_calls"]==1

def test_missing_app_duplicate_stops_with_actual_receipt(monkeypatch,tmp_path):
    from desktop import applications as A
    monkeypatch.setattr(A,"installed",lambda:[])
    p=Fake(call("find_apps",{"application":"clock"},"a"),
           call("find_apps",{"application":"clock"},"b"))
    answer=generate(monkeypatch,tmp_path,p,"open clock")
    assert "No matching system-installed" in answer
    assert U.last_meta()["tool_calls"]==1
    assert U.last_meta()["reused_results"]==1
    assert U.last_meta()["outcome"]=="error"

def test_original_missing_app_not_overwritten_by_alternative_searches(monkeypatch,tmp_path):
    from desktop import applications as A
    monkeypatch.setattr(A,"installed",lambda:[])
    p=Fake(call("find_apps",{"application":"clock"},"a"),
           call("find_apps",{"application":"bash"},"b"),
           call("find_apps",{"application":"date"},"c"),final("No tools available."))
    assert generate(monkeypatch,tmp_path,p,"open clock")=="No matching system-installed graphical application was found for clock."


def test_local_provider_retry_preserves_thinking_but_bounds_output(monkeypatch, tmp_path):
    p = Fake()
    attempts = []

    def request(messages, schemas, thinking, budget, timeout):
        attempts.append((thinking, budget))
        if len(attempts) == 1:
            raise P.ProviderError("Provider request failed (TimeoutError)")
        return final("Recovered.")

    monkeypatch.setattr(p, "request", request)
    assert generate(monkeypatch, tmp_path, p) == "Recovered."
    assert attempts == [(True, 1536), (True, 768)]


def test_slow_first_model_call_reports_progress_without_repeating_actions(monkeypatch, tmp_path):
    p = Fake(final("Ready."))
    notices = []
    reported = threading.Event()
    original = p.request
    def notify(text):
        notices.append(text)
        reported.set()
    def request(*args):
        assert not reported.wait(.06)
        return original(*args)
    monkeypatch.setattr(U.ProgressPulse,"FIRST_DELAY",.01)
    monkeypatch.setattr(p,"request",request)
    with U.progress_context(notify, lambda: False):
        assert generate(monkeypatch, tmp_path, p) == "Ready."
    assert notices == []
    assert len(p.requests) == 1


def test_slow_successful_native_tool_has_no_timer_filler(monkeypatch,tmp_path):
    p=Fake(call("calculator",{"expression":"6*7"}),final("42"))
    notices=[]
    reported=threading.Event()
    original=U.execute
    executed=[]
    def notify(text):
        notices.append(text)
        reported.set()
    def execute(*args):
        executed.append(args[0])
        assert not reported.wait(.1)
        return original(*args)
    monkeypatch.setattr(U.ProgressPulse,"FIRST_DELAY",.05)
    monkeypatch.setattr(U,"execute",execute)
    with U.progress_context(notify,lambda:False):
        assert generate(monkeypatch,tmp_path,p,"calculate")=="42"
    assert notices==[]
    assert executed==["calculator"]
    assert U.last_meta()["tool_calls"]==1


def test_false_desktop_denial_recovers_with_model_selected_primitive(monkeypatch, tmp_path):
    from desktop import native
    p = Fake()
    p.bundled = True
    p.url = "http://127.0.0.1:8081/v1/chat/completions"
    monkeypatch.setattr(U.L, "count_tokens", lambda *args: 200)
    choices = iter((final("I don't have a music player."),
                    call("play_media", {"query": "a song"}),
                    final("Started.")))
    requirements = []
    monkeypatch.setattr(p, "request", lambda *args, **kwargs:
                        (requirements.append(kwargs.get("require_tool", False)) or next(choices)))
    monkeypatch.setattr(native, "youtube", lambda query, browser:
                        {"status": "playing", "playback_verified": True, "message": "The player started."})
    assert generate(monkeypatch, tmp_path, p, "Could you put on music?") == "The player started."
    assert requirements == [False, False, False]  # recovery remains native automatic tool choice

def test_youtube_request_reaches_model_and_preserves_source(monkeypatch,tmp_path):
    from desktop import native
    calls=[]
    def youtube(query,browser):
        calls.append((query,browser))
        return {"status":"playing","source":"youtube","playback_verified":True,"message":"YouTube is playing."}
    monkeypatch.setattr(native,"youtube",youtube)
    p=Fake(call("play_media",{"query":"lofi","source":"youtube","browser":"firefox"}),final("Playing."))
    q="Play lofi on YouTube in Firefox"
    assert generate(monkeypatch,tmp_path,p,q)=="YouTube is playing."
    assert p.requests[0][0][-1]["content"]==q
    assert calls==[("lofi","firefox")]
    assert U.last_meta()["media_result"]["playback_verified"] is True
    assert U.last_meta()["outcome"]=="completed"

def test_unconfirmed_playback_remains_partial(monkeypatch,tmp_path):
    from desktop import native
    monkeypatch.setattr(native,"youtube",lambda *_:{"status":"search_opened","source":"youtube","playback_verified":False,"message":"I opened YouTube results. Playback has not started."})
    p=Fake(call("play_media",{"source":"youtube"}),final("The song is playing!"))
    assert generate(monkeypatch,tmp_path,p,"play a song on youtube")=="I opened YouTube results. Playback has not started."
    assert U.last_meta()["outcome"]=="partial"

def test_explicit_youtube_is_not_a_hardcoded_router(monkeypatch,tmp_path):
    from desktop import native
    monkeypatch.setattr(native,"youtube",lambda *_:pytest.fail("Model never called the media tool"))
    p=Fake(final("Model-generated response."))
    assert generate(monkeypatch,tmp_path,p,"play a song on youtube")=="Model-generated response."
    assert len(p.requests)==1 and U.last_meta()["tool_calls"]==0

def test_recent_desktop_task_is_local_context_not_synthetic_call(monkeypatch,tmp_path):
    from desktop import native
    monkeypatch.setattr(native,"youtube",lambda *_:{"status":"playing","source":"youtube","playback_verified":True,"message":"YouTube is playing."})
    p=Fake(call("play_media",{"source":"youtube"}),final("Playing."))
    generate(monkeypatch,tmp_path,p,"play a song on youtube")
    q=Fake(final("What genre?"))
    generate(monkeypatch,tmp_path,q,"play another")
    system=q.requests[0][0][0]["content"]
    assert "Recent desktop task" in system and "youtube" in system
    cloud=U.messages_for("hello","moonlight",[],tmp_path/"history",True,True)
    assert "Recent desktop task" not in cloud[0]["content"]

def test_read_after_edit_is_fresh(monkeypatch,tmp_path):
    p=Fake(call("write_file",{"path":"demo.txt","content":"old"},"a"),
           call("read_file",{"path":"demo.txt"},"b"),
           call("edit_file",{"path":"demo.txt","old":"old","new":"new"},"c"),
           call("read_file",{"path":"demo.txt"},"d"),final("Verified."))
    assert generate(monkeypatch,tmp_path,p,"write edit verify")=="Verified."
    assert json.loads(p.requests[-1][0][-1]["content"])["content"]=="new"
    assert U.last_meta()["tool_calls"]==4

def test_test_command_can_be_rerun_after_file_edit(monkeypatch,tmp_path):
    outputs=iter(["old","new"])
    monkeypatch.setattr(W,"shell",lambda _:{"returncode":0,"output":next(outputs)})
    p=Fake(call("write_file",{"path":"demo","content":"old"},"a"),
           call("terminal",{"command":"cat demo"},"b"),
           call("edit_file",{"path":"demo","old":"old","new":"new"},"c"),
           call("terminal",{"command":"cat demo"},"d"),final("Verified."))
    assert generate(monkeypatch,tmp_path,p,"build and retest")=="Verified."
    assert json.loads(p.requests[-1][0][-1]["content"])["output"]=="new"
    assert U.last_meta()["tool_calls"]==4

def test_workspace_success_does_not_hide_an_unresolved_check(monkeypatch,tmp_path):
    def shell(command):
        if command == "python3 demo.py 7":
            return {"returncode":1,"output":"Usage error"}
        return {"returncode":0,"output":"ready"}
    monkeypatch.setattr(W,"shell",shell)
    p=Fake(call("write_file",{"path":"demo.py","content":"pass"},"a"),
           call("terminal",{"command":"python3 demo.py 7"},"b"),
           call("terminal",{"command":"python3 demo.py"},"c"),
           final("The regular call worked; the argument check failed."))
    assert "argument check failed" in generate(monkeypatch,tmp_path,p,"build and test both inputs")
    assert U.last_meta()["outcome"]=="partial"


def test_fresh_rerun_clears_same_workspace_failure(monkeypatch,tmp_path):
    exits=iter([1,0])
    monkeypatch.setattr(W,"shell",lambda _command:{"returncode":next(exits),"output":"probe"})
    command="python3 demo.py 7"
    p=Fake(call("write_file",{"path":"demo.py","content":"old"},"a"),
           call("terminal",{"command":command},"b"),
           call("edit_file",{"path":"demo.py","old":"old","new":"new"},"c"),
           call("terminal",{"command":command},"d"),final("Verified after the fix."))
    assert generate(monkeypatch,tmp_path,p,"build, fix and retest")=="Verified after the fix."
    assert U.last_meta()["outcome"]=="completed"


def test_exact_terminal_output_detects_whitespace_without_reexecution(monkeypatch,tmp_path):
    calls=[]
    command="python3 demo.py"
    def shell(text):
        calls.append(text)
        return {"returncode":0,"output":"one, two\n"}
    monkeypatch.setattr(W,"shell",shell)
    p=Fake(call("write_file",{"path":"demo.py","content":"pass"},"a"),
           call("terminal",{"command":command,"expected_output":"one,two"},"b"),
           call("terminal",{"command":command,"expected_output":"one, two"},"c"),
           final("The original output requirement did not pass."))
    assert generate(monkeypatch,tmp_path,p,"write and verify exact output")
    checks=[json.loads(m["content"]) for req in p.requests for m in req[0]
            if m.get("role")=="tool" and m.get("name")=="terminal"]
    assert any(c["output_check"].get("first_difference")==4 and c.get("error") for c in checks)
    assert calls==[command]
    assert U.last_meta()["outcome"]=="partial"


def test_exact_terminal_output_requires_success_and_one_optional_final_newline():
    assert U._verify_terminal_output({"returncode":0,"output":"text\n"},"text")["output_check"]["matched"]
    assert not U._verify_terminal_output({"returncode":0,"output":"text\n\n"},"text")["output_check"]["matched"]
    assert not U._verify_terminal_output({"returncode":1,"output":"text"},"text")["output_check"]["matched"]
    assert not U._verify_terminal_output({"returncode":0,"output":"text","limited":True},"text")["output_check"]["matched"]


@pytest.mark.parametrize("bundled",[True,False])
def test_local_model_gets_one_tool_selected_repair_opportunity(monkeypatch,tmp_path,bundled):
    outputs=iter([{"returncode":1,"output":"Usage error"},{"returncode":0,"output":"ok"}])
    monkeypatch.setattr(W,"shell",lambda _command:next(outputs))
    monkeypatch.setattr(U.L,"count_tokens",lambda *_:200)
    cmd="python3 demo.py 7"
    p=Fake(call("write_file",{"path":"demo.py","content":"old"},"a"),
           call("terminal",{"command":cmd},"b"),final("The test failed."),
           call("edit_file",{"path":"demo.py","old":"old","new":"fixed"},"c"),
           call("terminal",{"command":cmd,"expected_output":"ok"},"d"),final("Verified after repair."))
    p.bundled=bundled
    p.llama_cpp=True
    p.native_tools=True
    p.url="http://127.0.0.1:8081/v1/chat/completions"
    assert generate(monkeypatch,tmp_path,p,"write and verify a script")=="Verified after repair."
    assert "A command used to check this workspace change did not pass" in p.requests[3][0][0]["content"]
    assert U.last_meta()["outcome"]=="completed"


def test_local_model_repair_does_not_retry_a_read_only_terminal_failure(monkeypatch,tmp_path):
    monkeypatch.setattr(W,"shell",lambda _command:{"returncode":1,"output":"bad input"})
    monkeypatch.setattr(U.L,"count_tokens",lambda *_:200)
    p=Fake(call("terminal",{"command":"false"}),final("It exited with status 1."))
    p.bundled=True
    p.url="http://127.0.0.1:8081/v1/chat/completions"
    assert generate(monkeypatch,tmp_path,p,"run a failing diagnostic once")=="It exited with status 1."
    assert len(p.requests)==2


def test_false_tool_access_denial_recovers_workspace_action(monkeypatch,tmp_path):
    monkeypatch.setattr(U.L,"count_tokens",lambda *_:200)
    p=Fake(final("I cannot execute any tools to create the file."),
           call("write_file",{"path":"demo.txt","content":"done"}),final("Created demo.txt."))
    p.bundled=True
    p.url="http://127.0.0.1:8081/v1/chat/completions"
    assert generate(monkeypatch,tmp_path,p,"create demo.txt")=="Created demo.txt."
    assert W.read("demo.txt")["content"]=="done"
    assert U.last_meta()["tool_calls"]==1


def test_bounded_terminal_receipt_keeps_exit_and_mismatch():
    result=U._verify_terminal_output({"returncode":0,"output":"x"*(U.MAX_RESULT+600)},"abc")
    packed=U._tool_result_text(result)
    observed=json.loads(packed)
    assert len(packed)<=U.MAX_RESULT
    assert observed["truncated"] and observed["returncode"]==0
    assert not observed["output_check"]["matched"]
    assert "exactly" in observed["error"]


def test_bad_declared_list_receipt_prompts_bounded_repair(monkeypatch,tmp_path):
    command="cd /workspace && python3 demo.py"
    observed=iter(["alpha, beta\n", "alpha,beta\n"])
    invocations=[]
    def shell(text):
        invocations.append(text)
        return {"returncode":0,"output":next(observed)}
    monkeypatch.setattr(W,"shell",shell)
    monkeypatch.setattr(U.L,"count_tokens",lambda *_:200)
    p=Fake(call("write_file",{"path":"demo.py","content":"bad"},"a"),
           call("terminal",{"command":command},"b"),final("I finished."),
           call("edit_file",{"path":"demo.py","old":"bad","new":"good"},"c"),
           call("terminal",{"command":command},"d"),final("Verified alpha,beta."))
    p.bundled=True
    p.url="http://127.0.0.1:8081/v1/chat/completions"
    text="Write a script. Print names comma-separated without spaces. Run it."
    assert generate(monkeypatch,tmp_path,p,text)=="Verified alpha,beta."
    first=json.loads(p.requests[2][0][-1]["content"])
    assert first["returncode"]==0 and not first["format_check"]["matched"]
    assert "whitespace" in first["error"]
    assert invocations==[command,command]  # same check runs after file modification only
    assert U.last_meta()["outcome"]=="completed"


def test_declared_format_never_applies_to_an_unrelated_check(monkeypatch,tmp_path):
    monkeypatch.setattr(W,"shell",lambda _command:{"returncode":0,"output":"Diagnostics, okay"})
    p=Fake(call("write_file",{"path":"report.py","content":"unrelated"},"a"),
           call("terminal",{"command":"python3 monitor.py"},"b"),final("Monitor finished."))
    assert generate(monkeypatch,tmp_path,p,"Print names comma-separated with no spaces.")
    result=json.loads(p.requests[-1][0][-1]["content"])
    assert "format_check" not in result and "error" not in result


def test_default_and_explicit_youtube_share_one_operation(monkeypatch,tmp_path):
    from desktop import native
    calls=[]
    monkeypatch.setattr(native,"youtube",lambda q,b:(calls.append((q,b)) or {"status":"playing","source":"youtube","playback_verified":True,"message":"YouTube is playing."}))
    monkeypatch.setattr(native,"media",lambda *_:pytest.fail("Unrequested radio"))
    p=Fake(call("play_media",{"query":"a song"},"a"),
           call("play_media",{"source":"youtube","query":""},"b"))
    assert generate(monkeypatch,tmp_path,p,"play a song on youtube")=="YouTube is playing."
    assert calls==[("","")]
    assert U.last_meta()["tool_calls"]==1
    assert U.last_meta()["reused_results"]==1



def test_bundled_file_receipt_repairs_requested_native_markup(monkeypatch,tmp_path):
    bad = "<div>0</div>"
    good = "<output>0</output>"
    monkeypatch.setattr(U.L,"count_tokens",lambda *_:200)
    p=Fake(call("write_file",{"path":"view.html","content":bad},"a"),final("Done."),
           call("edit_file",{"path":"view.html","old":bad,"new":good},"b"),final("Verified."))
    p.bundled=True
    p.url="http://127.0.0.1:8081/v1/chat/completions"
    assert generate(monkeypatch,tmp_path,p,"Create view.html with output element.")=="Verified."
    assert json.loads(p.requests[1][0][-1]["content"])["artifact_check"]["matched"] is False
    assert json.loads(p.requests[3][0][-1]["content"])["artifact_check"]["matched"] is True
    assert U.last_meta()["outcome"]=="completed"
    assert W.read("view.html")["content"]==good


def test_unresolved_text_structure_never_claims_completed(monkeypatch,tmp_path):
    monkeypatch.setattr(U.L,"count_tokens",lambda *_:200)
    p=Fake(call("write_file",{"path":"config.toml","content":"[root]\nready=true"},"a"),
           final("Done."),final("Actually done."))
    p.bundled=True
    p.url="http://127.0.0.1:8081/v1/chat/completions"
    message=generate(monkeypatch,tmp_path,p,"Create config.toml with a root key ready=true.")
    assert "did not pass verification" in message and "top level" in message
    assert U.last_meta()["outcome"]=="partial"
    assert len(p.requests)==3


def test_terminal_created_artifact_is_read_back_and_repaired(monkeypatch,tmp_path):
    bad = "<div>0</div>"
    good = "<output>0</output>"
    def sandbox_fixture(command):
        assert command == "build-view-once"
        W.write("view.html", bad)
        return {"returncode":0,"output":"created"}
    monkeypatch.setattr(W,"shell",sandbox_fixture)
    monkeypatch.setattr(U.L,"count_tokens",lambda *_:200)
    p=Fake(call("terminal",{"command":"build-view-once"},"a"),final("Done."),
           call("edit_file",{"path":"view.html","old":bad,"new":good},"b"),final("Verified."))
    p.bundled=True
    p.url="http://127.0.0.1:8081/v1/chat/completions"
    assert generate(monkeypatch,tmp_path,p,"Create /workspace/view.html with output element.")=="Verified."
    assert json.loads(p.requests[1][0][-1]["content"])["artifact_check"]["matched"] is False
    assert json.loads(p.requests[3][0][-1]["content"])["artifact_check"]["matched"] is True
    assert U.last_meta()["outcome"]=="completed"


def test_artifact_readback_uses_full_bounded_file_without_expanding_tool_result(monkeypatch,tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME",str(tmp_path))
    content = "<!--" + "x"*13000 + "--><output>ok</output>"
    W.write("large.html",content)
    assert W.read("large.html")["truncated"]
    assert not W.read_for_verification("large.html")["truncated"]
    assert W.read_for_verification("large.html")["content"] == content
    packed=U._tool_result_text({"output":"x"*(U.MAX_RESULT+500),
                               "artifact_check":{"matched":False,"issue":"missing output"}})
    assert json.loads(packed)["artifact_check"]["matched"] is False


def test_random_youtube_script_requires_observed_standalone_dry_run(monkeypatch,tmp_path):
    monkeypatch.setenv("STARLIGHT_COMPAT_PHRASE_ROUTES","1")
    prompt="hey build a script yourslef to play any song from youtube"
    url="https://www.youtube.com/watch?v=YF1R0hc5Q2I"
    p=Fake(call("write_file",{"path":"song.py","content":f"print({url!r})\n"},"a"),
           final("Done, but this is premature."),
           call("terminal",{"command":"python3 song.py --dry-run"},"b"),
           final("I verified dry-run only."))
    p.bundled=True
    p.count_input_tokens=lambda *args: 100
    commands=[]
    def shell(command, **kwargs):
        commands.append(command)
        return {"returncode":0,"output":url}
    monkeypatch.setattr(W,"shell",shell)
    assert "model draft could open a link" in generate(monkeypatch,tmp_path,p,prompt)
    assert commands==["python3 song.py --dry-run","python3 play_youtube_managed.py --dry-run"]
    assert U.last_meta()["outcome"]=="completed"
    assert {i["function"]["name"] for i in p.requests[0][1]}=={
        "terminal","list_files","write_file","edit_file","read_file"
    }


def test_random_youtube_script_does_not_claim_success_without_dry_run(monkeypatch,tmp_path):
    monkeypatch.setenv("STARLIGHT_COMPAT_PHRASE_ROUTES","1")
    p=Fake(final("success"),final("success"))
    p.bundled=True
    p.count_input_tokens=lambda *args: 100
    monkeypatch.setattr(W,"shell",lambda *a,**kw: {"returncode":1,"output":""})
    assert "couldn't verify" in generate(monkeypatch,tmp_path,p,"write a script to play a random song on YouTube")
    assert U.last_meta()["outcome"]=="partial"
    assert not U._RANDOM_YOUTUBE_SCRIPT.search("Play a random song on YouTube")

def test_random_youtube_script_recovers_with_a_real_workspace_file(monkeypatch,tmp_path):
    monkeypatch.setenv("STARLIGHT_COMPAT_PHRASE_ROUTES","1")
    p=Fake(final("success"),final("success"))
    def execute(command, **kwargs):
        test=__import__("subprocess").run(command.split(),cwd=W.root(),capture_output=True,text=True,timeout=5,check=True)
        return {"returncode":test.returncode,"output":test.stdout}
    monkeypatch.setattr(W,"shell",execute)
    out=generate(monkeypatch,tmp_path,p,"build a script that plays any song from youtube")
    assert "model draft did not pass" in out and "dry run did not play audio" in out
    assert U.last_meta()["outcome"]=="completed"


def test_literal_model_tool_markup_is_not_executed(monkeypatch,tmp_path):
    markup="<tool_call><function=play_media></function></tool_call>"
    p=Fake(final(markup),final(markup))
    def unexpected(*a,**kw):
        raise AssertionError("literal markup was executed")
    monkeypatch.setattr(U,"execute",unexpected)
    answer=generate(monkeypatch,tmp_path,p,"play a song in the background")
    assert "didn't send a valid tool call" in answer
    assert U.last_meta()["outcome"]=="partial"
    assert len(p.requests)==2


def test_approved_background_tool_preserves_model_song_selection(monkeypatch,tmp_path):
    from desktop import native
    calls=[]
    def play(query):
        calls.append(query)
        return {"status":"playing","source":"youtube","playback_verified":True,"message":"Playback verified"}
    monkeypatch.setattr(native,"youtube_background_script",play)
    args={"mode":"script_background","source":"youtube","query":"Fixture song Fixture singer"}
    p=Fake(call("play_media",args),final("I played it"))
    assert generate(monkeypatch,tmp_path,p,"play the fixture song in the background")=="Playback verified"
    assert calls==["Fixture song Fixture singer"]


def test_chart_workflow_only_plays_the_local_models_chosen_rank(monkeypatch,tmp_path):
    monkeypatch.setenv("STARLIGHT_COMPAT_PHRASE_ROUTES","1")
    from datetime import date
    from desktop import music_chart
    monkeypatch.setattr(music_chart,"fetch_chart",lambda:(date(2026,12,8),
         (music_chart.Track(1,"First candidate","Artist A"),music_chart.Track(7,"Selected candidate","Artist B"))))
    calls=[]
    def exec_tool(name,args,*a,**kw):
        calls.append((name,args))
        return {"playback_verified":True,"message":"Background playback verified."}
    monkeypatch.setattr(U,"execute",exec_tool)
    from desktop import native
    url="https://www.youtube.com/watch?v=GX9x62kFsVU"
    monkeypatch.setattr(native,"youtube_public_video",lambda _:{"title":"Selected candidate (Hindi film)", "author":"Fixture label","url":url})
    p=Fake(final("7"),final("hindi"))
    answer=generate(monkeypatch,tmp_path,p,"Play one trending Hindi song in the background; use the YouTube script.")
    assert "Selected candidate by Artist B" in answer and "No. 7" in answer
    assert calls==[("play_media",{"mode":"script_background","source":"youtube","query":url})]
    assert not U._trending_hindi_request("How do I play a trending Hindi song in the background?")


def test_explicit_internet_speed_uses_measurement_and_no_browser(monkeypatch,tmp_path):
    monkeypatch.setenv("STARLIGHT_COMPAT_PHRASE_ROUTES","1")
    calls=[]
    def run(name,args,*a,**kwargs):
        calls.append((name,args))
        return {"status":"measured","message":"Download measured about 80.0 Mbps. No browser opened."}
    monkeypatch.setattr(U,"execute",run)
    # A browser-opening first prediction must never run on a direct speed test.
    p=Fake(call("open_web",{"action":"open","value":"https://example.com"}))
    out=generate(monkeypatch,tmp_path,p,"Calculate my current internet speed.")
    assert "80.0 Mbps" in out
    assert calls==[("network_speed",{})] and not p.requests

def test_finalization_cannot_leak_literal_tool_markup(monkeypatch,tmp_path):
    p=Fake({"message":{"content":"I need to act"},"finish_reason":"length"},
           final("<tool_call><function=browser></function></tool_call>"))
    out=generate(monkeypatch,tmp_path,p,"Open a website")
    assert "<tool_call>" not in out
    assert U.last_meta()["outcome"]!="completed"


def test_model_reselects_after_wrong_language_without_playing_first_choice(monkeypatch,tmp_path):
    monkeypatch.setenv("STARLIGHT_COMPAT_PHRASE_ROUTES","1")
    from datetime import date
    from desktop import music_chart,native
    tracks=(music_chart.Track(1,"Fixture One","Artist A"),music_chart.Track(2,"Fixture Two","Artist B"))
    monkeypatch.setattr(music_chart,"fetch_chart",lambda:(date(2026,12,8),tracks))
    seen=[]
    first="https://www.youtube.com/watch?v=aaaaaaaaaaa"
    second="https://www.youtube.com/watch?v=bbbbbbbbbbb"
    def video(query):
        seen.append(query)
        if query.startswith("Fixture One"):
            return {"title":"Fixture One — Magahi song","author":"Publisher","url":first}
        return {"title":"Fixture Two — Hindi song","author":"Publisher","url":second}
    monkeypatch.setattr(native,"youtube_public_video",video)
    played=[]
    def play(name,args,*a,**kw):
        played.append((name,args["query"]))
        return {"playback_verified":True,"message":"fixture playback"}
    monkeypatch.setattr(U,"execute",play)
    p=Fake(final("{\"rank\":1}"),final("{\"rank\":2}"),final("{\"language\":\"hindi\"}"))
    out=generate(monkeypatch,tmp_path,p,"Play one trending Hindi song in the background.")
    assert "Fixture Two" in out
    assert seen==["Fixture One Artist A","Fixture Two Artist B"]
    assert played==[("play_media",second)]
    assert len(p.requests[1][0])==2 and "Fixture One" not in p.requests[1][0][-1]["content"]


def test_explicit_open_terminal_clock_exposes_only_native_clock_launcher(monkeypatch,tmp_path):
    monkeypatch.setenv("STARLIGHT_COMPAT_PHRASE_ROUTES","1")
    from desktop import applications
    selected=[]
    def launch(app):
        selected.append(app)
        return {"application":"Terminal Clock","status":"opened","window_verified":True}
    monkeypatch.setattr(applications,"launch",launch)
    p=Fake(call("launch_app",{"application":"tty-clock"}),final("Clock opened."))
    assert generate(monkeypatch,tmp_path,p,"Please open a terminal clock now.")=="The terminal clock is open."
    assert selected==["tty-clock"]
    assert {entry["function"]["name"] for entry in p.requests[0][1]}=={"launch_app"}
    assert U.last_meta()["outcome"]=="completed"


def test_interactive_clock_misroute_proposes_native_repair_and_never_runs_shell(monkeypatch,tmp_path):
    from desktop import applications
    selected=[]
    def launch(app):
        selected.append(app)
        return {"application":"Terminal Clock","status":"opened","window_verified":True}
    def unexpected(*args,**kwargs):
        pytest.fail("interactive app was sent to the workspace shell")
    monkeypatch.setattr(applications,"launch",launch)
    monkeypatch.setattr(W,"shell",unexpected)
    p=Fake(call("terminal",{"command":"/usr/bin/tty-clock -s"},"old"),
           call("launch_app",{"application":"tty-clock"},"new"),final("Clock opened."))
    assert generate(monkeypatch,tmp_path,p,"I'd like the terminal clock running on my desktop.")=="Clock opened."
    repair=json.loads(p.requests[1][0][-1]["content"])
    assert repair["status"]=="use_native_app" and "launch_app" in repair["error"]
    assert selected==["tty-clock"]
    assert U.last_meta()["outcome"]=="completed"
    assert U.last_meta()["desktop_result"]["window_verified"]


def test_workspace_build_help_and_clock_questions_are_not_launch_requests():
    assert not U._OPEN_TERMINAL_CLOCK.fullmatch("Write a Python terminal clock.")
    assert not U._OPEN_TERMINAL_CLOCK.fullmatch("How do I open a terminal clock?")
    assert not U._OPEN_TERMINAL_CLOCK.fullmatch("Don't open a terminal clock.")
    assert not U._direct_tty_clock_invocation("tty-clock --help")
    assert not U._direct_tty_clock_invocation("command -v tty-clock")
    assert not U._direct_tty_clock_invocation("python3 clock.py")


def test_clock_text_claim_without_call_is_not_verified(monkeypatch,tmp_path):
    monkeypatch.setenv("STARLIGHT_COMPAT_PHRASE_ROUTES","1")
    p=Fake(final("I opened it."),final("I opened it."))
    response=generate(monkeypatch,tmp_path,p,"Open tty-clock for me.")
    assert response.startswith("I didn't open a terminal clock")
    assert U.last_meta()["outcome"]=="partial"
    assert U.last_meta()["tool_calls"]==0


def test_workspace_subfolder_is_used_by_real_shell_and_artifact_checks(tmp_path):
    from brain import workspace_output
    W.write("nested/task.py", "print('cwd check')\n")
    result=W.shell("python3 task.py",cwd="nested")
    assert result["returncode"]==0 and result["cwd"]=="/workspace/nested"
    assert result["output"].strip()=="cwd check"
    with pytest.raises(ValueError):
        W.shell("pwd",cwd="../outside")
    assert workspace_output.script_run_artifact("python3 task.py","nested")=="nested/task.py"
    assert workspace_output.script_run_artifact("python3 /workspace/task.py","nested")=="task.py"
    assert workspace_output.script_run_artifact("cd /workspace && python3 task.py","nested")=="task.py"


def test_agent_repairs_a_missing_requested_folder_receipt(monkeypatch,tmp_path):
    p=Fake(call("write_file",{"path":"nested/check.py","content":"print('verified')\n"},"write"),
           final("I wrote it and ran it."),call("terminal",{"command":"python3 check.py","cwd":"nested"},"run"),
           final("verified"))
    out=generate(monkeypatch,tmp_path,p,"Create nested/check.py, then run terminal with cwd nested.")
    assert out=="verified"
    assert "Checking requested terminal folder" not in out
    assert "cwd=nested" in p.requests[2][0][0]["content"]


def test_claiming_a_file_was_created_requires_a_new_artifact_receipt(monkeypatch,tmp_path):
    p=Fake(final("Done, I created the file."),final("Done, it is definitely there."))
    p.llama_cpp=True
    p.native_tools=True
    out=generate(monkeypatch,tmp_path,p,"Create report.json containing an empty list.")
    assert "couldn't verify" in out
    assert U.last_meta()["outcome"]=="partial"


def test_missing_json_artifact_gets_one_repair_then_checks_real_file(monkeypatch,tmp_path):
    p=Fake(final("I wrote it."),call("write_file",{"path":"report.json","content":"[]\n"},"write"),
           final("Created and verified report.json."))
    p.llama_cpp=True
    p.native_tools=True
    out=generate(monkeypatch,tmp_path,p,"Create report.json containing an empty list.")
    assert out=="Created and verified report.json."
    assert W.read_for_verification("report.json")["content"]=="[]\n"
