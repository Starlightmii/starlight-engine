"""Local owner workflows with no real desktop side effects."""
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from brain import memory, self_control, task_runtime, terminal_python, universal as U, workspace
from desktop import access, applications, programs, terminal
from test_universal_agent import Fake, call, final, generate, isolated
import voice_loop as V

CLOCK = "make a python clock in terminal and open it don't open prebuilds ok"
SOURCE = """import time
while True:
    print(time.strftime('%H:%M:%S'), flush=True)
    time.sleep(1)
"""


def write(source=SOURCE, path="clock.py", id="write"):
    return call("write_file", {"path":path, "content":source}, id)


@pytest.fixture
def legacy_programs(monkeypatch):
    """Compatibility routes remain opt-in and outside Full system mode."""
    monkeypatch.setenv("STARLIGHT_LEGACY_PROGRAM_ROUTES", "1")
    access.set_mode("full")


@pytest.fixture
def generic_full(monkeypatch):
    access.set_mode("system")
    # Full must keep the generic catalog even if legacy compatibility is enabled.
    monkeypatch.setenv("STARLIGHT_LEGACY_PROGRAM_ROUTES", "1")
    for name in ("intent", "run", "validate_source"):
        monkeypatch.setattr(terminal_python, name,
                            lambda *a, **kw: pytest.fail("legacy custom-program route invoked"))


def test_system_is_separate_from_old_full_and_ordinary_owner_executes(monkeypatch, tmp_path):
    access.set_mode("full")
    assert access.mode()=="full"
    access.set_mode("system")
    model = Fake(call("terminal",{"command":"printf 'verified host'"}), final("done"))
    assert generate(monkeypatch,tmp_path,model,"print verified host on my PC")=="done"
    packet = json.loads(model.requests[1][0][-1]["content"])
    assert packet["stdout"]=="verified host" and packet["returncode"]==0 and packet["verified"]
    assert not terminal.pending()
    access.set_mode("ask")
    assert terminal.owner_script("echo hi",local_owner=True)["kind"]=="approval"


def test_system_does_not_grant_unbound_or_guest_execution(monkeypatch, tmp_path):
    access.set_mode("system")
    monkeypatch.setattr(terminal,"run_host",lambda *a,**kw:pytest.fail("unexpected host execution"))
    assert terminal.owner_script("echo hi")["kind"]=="approval"
    guest=Fake(final("hello"))
    generate(monkeypatch,tmp_path,guest,speaker="other")
    assert guest.requests[0][1]==[]


def test_local_decision_is_exact_once_and_rejects_stale_items(tmp_path,monkeypatch):
    first = terminal.propose("printf 'local test'",shell_review=True)
    with pytest.raises(ValueError):
        terminal.decide(dict(first,command="echo changed"),True)
    assert terminal.decide(first,True)["status"]=="completed"
    with pytest.raises(FileNotFoundError):
        terminal.decide(first,True)
    item = terminal.propose("printf hello",shell_review=True)
    assert terminal.decide(item,False)["status"]=="cancelled"
    expired = terminal.propose("echo test",shell_review=True)
    monkeypatch.setattr(terminal.time,"time",lambda:expired["expires"]+1)
    with pytest.raises(ValueError,match="expired"):
        terminal.decide(expired,True)


@pytest.mark.parametrize("text", [CLOCK,"make a python clock and open it in terminal don't use prebuilds",
                                   "wrtie a python clock and open it in terminal here ok"])
def test_build_opens_exact_new_source_without_substituting_installed_clock(
        monkeypatch,tmp_path,text,generic_full):
    workspace.write("clock.py","old source")
    fresh = "fresh_clock.py"
    launches = []
    def launch(command, **options):
        launches.append((command, options))
        assert options["owner"] and not options["cancelled"]()
        assert workspace.read(fresh)["content"] == SOURCE
        return {"status":"opened", "environment":"host", "cwd":str(workspace.root()),
                "window_verified":True, "verified":True, "command_finished":False}
    monkeypatch.setattr(programs,"launch",launch)
    monkeypatch.setattr(applications,"launch",lambda *a:pytest.fail("installed app"))
    model = Fake(write(path=fresh),
                 call("terminal",{"command":"python3 -m py_compile "+fresh},"compile"),
                 call("open_terminal",{"command":"python3 "+fresh,"cwd":str(workspace.root()),
                                       "title":"My fresh program"},"launch"),
                 final("I checked fresh_clock.py and opened its verified terminal window."))
    answer = generate(monkeypatch,tmp_path,model,text)
    assert U.last_meta()["outcome"]=="completed" and fresh in answer
    assert launches[0][0] == "python3 "+fresh and len(launches)==1
    assert launches[0][1]["cwd"] == str(workspace.root()) and not terminal.pending()
    expected={"list_files","read_file","write_file","edit_file","terminal","process",
              "open_terminal","open_web","browser","memory","assistant","task_state","admin_command"}
    assert all({schema["function"]["name"] for schema in schemas}==expected
               for _, schemas in model.requests)
    syntax = json.loads(model.requests[2][0][-1]["content"])
    opened = json.loads(model.requests[3][0][-1]["content"])
    assert syntax["returncode"]==0 and syntax["environment"]=="host"
    assert opened["window_verified"] and opened["command_finished"] is False
    assert workspace.read(fresh)["content"]==SOURCE
    assert workspace.read("clock.py")["content"]=="old source"


def test_legacy_loader_ticks_and_refuses_changed_content(tmp_path,legacy_programs):
    saved=workspace.write("clock.py",SOURCE)
    path=workspace.path("clock.py")
    argv=[sys.executable,"-I","-u","-B","-c",terminal_python._LOADER,str(path),saved["sha256"]]
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        subprocess.run(argv,capture_output=True,timeout=1.6)
    lines=caught.value.stdout.splitlines()
    assert len(lines)>=2 and lines[0]!=lines[1]
    path.write_text("print('wrong file')")
    result=subprocess.run(argv,capture_output=True,timeout=3)
    assert result.returncode and not result.stdout and b"source changed" in result.stderr


def test_legacy_clock_approval_carries_file_and_hash(monkeypatch,tmp_path,legacy_programs):
    access.set_mode("ask")
    answer=generate(monkeypatch,tmp_path,Fake(write()),CLOCK)
    item,=terminal.pending()
    assert str(workspace.path("clock.py")) in item["command"]
    assert workspace.read("clock.py")["sha256"] in item["command"]
    assert "F9" in answer and U.last_meta()["outcome"]=="approval"


def test_denied_run_is_save_only(monkeypatch,tmp_path,generic_full):
    monkeypatch.setattr(programs,"launch",lambda *a,**kw:pytest.fail("negated launch"))
    model=Fake(write(),call("terminal",{"command":"python3 -m py_compile clock.py"},"compile"),
               final("Saved clock.py and checked its syntax."))
    answer=generate(monkeypatch,tmp_path,model,"create a Python terminal clock but don't open it")
    assert "Saved" in answer and workspace.read("clock.py")["content"]==SOURCE
    assert U.last_meta()["outcome"]=="completed"
    result=json.loads(model.requests[2][0][-1]["content"])
    assert result["returncode"]==0 and result["environment"]=="host"


def test_generic_syntax_failure_does_not_open_or_claim_completion(
        monkeypatch,tmp_path,generic_full):
    monkeypatch.setattr(programs,"launch",lambda *a,**kw:pytest.fail("failed source launched"))
    model=Fake(write("while :"),call("terminal",{"command":"python3 -m py_compile clock.py"},"compile"),
               final("Done."), final("Done."), final("Done."))
    answer=generate(monkeypatch,tmp_path,model,CLOCK)
    result=json.loads(model.requests[2][0][-1]["content"])
    assert result["returncode"]!=0 and "SyntaxError" in result["output"]
    assert workspace.read("clock.py")["content"]=="while :"
    assert U.last_meta()["outcome"]=="partial" and U.last_meta()["tool_errors"]>=1
    assert "opened" not in answer.lower() or "nothing was opened" in answer.lower()
    assert "fail" in answer.lower() or "error" in answer.lower()
    assert answer != "Done." and "terminal" in answer.lower()


def test_generic_unverified_window_cannot_be_reported_completed(
        monkeypatch,tmp_path,generic_full):
    launches=[]
    def launch(command,**options):
        launches.append(command)
        return {"status":"launch_unconfirmed", "environment":"host", "verified":False,
                "window_verified":False, "command_finished":False}
    monkeypatch.setattr(programs,"launch",launch)
    model=Fake(write(),call("terminal",{"command":"python3 -m py_compile clock.py"},"compile"),
               call("open_terminal",{"command":"python3 clock.py"},"launch"),final("Done."))
    answer=generate(monkeypatch,tmp_path,model,CLOCK)
    result=json.loads(model.requests[3][0][-1]["content"])
    assert result["window_verified"] is False and result["command_finished"] is False
    assert launches==["python3 clock.py"]
    assert U.last_meta()["outcome"]=="partial" and answer!="Done."
    assert any(word in answer.lower() for word in ("unconfirmed","could not be verified","couldn't verify","not verified"))


def test_legacy_clock_blocks_bad_code_and_false_completion(monkeypatch,tmp_path,legacy_programs):
    model=Fake(write("import os\nos.system('tty-clock')"),write("while :"),final("Done"))
    out=generate(monkeypatch,tmp_path,model,CLOCK)
    assert "Nothing was opened" in out and not workspace.ls()["entries"]
    monkeypatch.setattr(terminal_python,"launch",lambda *a:{"status":"launch_requested"})
    answer=generate(monkeypatch,tmp_path,Fake(write()),CLOCK)
    assert "couldn't verify" in answer and U.last_meta()["outcome"]=="partial"


def test_recall_direct_and_cross_persona_never_runs_a_model(monkeypatch,tmp_path):
    path=tmp_path/"history"
    path.write_text(json.dumps({"user":CLOCK,"assistant":"","persona":"moonlight"})+"\n")
    for request in ("what was my last prompt?", "What is my previous request?", "do you remember my last prompt"):
        answer="".join(U.generate(request,"zero_two",[],path,mode="local"))
        assert CLOCK in answer and "Moonlight" in answer
        assert CLOCK not in generate(monkeypatch,tmp_path,Fake(),request,speaker="other")
    assert CLOCK not in U.messages_for("follow up","moonlight",[],path,True,True)[0]["content"]


def test_notes_and_recall_in_universal_mode(monkeypatch,tmp_path):
    assert "Saved" in generate(monkeypatch,tmp_path,Fake(),"remember that my editor is Neovim")
    assert "Neovim" in generate(monkeypatch,tmp_path,Fake(),"show my notes")
    assert "Neovim" not in generate(monkeypatch,tmp_path,Fake(),"show my notes",speaker="other")
    monkeypatch.setattr(memory,"vault_hits",lambda *_:[])
    model=Fake(final("Neovim"))
    generate(monkeypatch,tmp_path,model,"what is my editor?")
    assert "Neovim" in model.requests[0][0][0]["content"]


def test_voice_loop_keeps_owner_prompt_without_private_output(monkeypatch,tmp_path):
    log=tmp_path/"conversation.jsonl"
    monkeypatch.setattr(V,"CONVO_LOG_PATH",str(log))
    monkeypatch.setattr(V,"_SHARED_HISTORY",{})
    monkeypatch.setattr(V,"LLM_STREAM_ENABLED",True)
    def respond(*args, **kwargs):
        U._TLS.meta.update(private=True,outcome="approval")
        yield "PRIVATE COMMAND CONTENT"
    monkeypatch.setattr(V,"llm_stream_guarded",respond)
    def turn(text,speaker):
        return V.VoiceLoop().process_command(np.zeros(1600,dtype=np.int16),"moonlight",
            pre_transcript=text,text_input=True,speak=False,speaker=speaker)
    turn(CLOCK,"starlight")
    turn("visitor text","other")
    assert memory.previous_utterance(log)[0]==CLOCK
    assert "PRIVATE" not in log.read_text() and "visitor" not in log.read_text()
    assert memory.conversation_hits("clock",log)
    assert CLOCK in U.messages_for("change its theme","moonlight",[],log,True,False)[0]["content"]


def test_old_tool_request_recovered_before_next_chat(monkeypatch,tmp_path):
    path=tmp_path/"history"
    path.write_text(json.dumps({"ts":time.time()-60,"user":"old chat","assistant":"yes"})+"\n")
    access.set_mode("system")
    generate(monkeypatch,tmp_path,Fake(write(),final("Saved the new source.")),CLOCK)
    assert memory.previous_utterance(path)[0]==CLOCK
    with path.open("a") as dest:
        dest.write(json.dumps({"ts":time.time()+1,"user":"new chat","assistant":"yes"})+"\n")
    assert memory.previous_utterance(path)[0]=="new chat"
