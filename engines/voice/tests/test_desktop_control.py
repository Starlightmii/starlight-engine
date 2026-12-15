import json
from pathlib import Path
import pytest
from desktop import terminal,browser,actions
from brain import agent,tools,tool_dialog
import local_inference as L

@pytest.mark.parametrize("command",["sudo pacman -S foo","uname -a; echo extra","ls | head","echo $(date)","echo > file","ls\nwhoami"])
def test_shell_or_privileged_commands_not_executed(command):
    with pytest.raises(ValueError):
        terminal.parse(command)

def test_literal_command_retains_case_and_quoting():
    r=actions.parse_request('terminal: mkdir "My New Project"')
    assert r==("terminal",'mkdir "My New Project"')
    assert terminal.parse(r[1])==["mkdir","My New Project"]
    assert terminal.safe_argv(["ls","-l","/etc"]) is None

def test_safe_argv_is_narrow():
    assert terminal.safe_argv(["uname","-s"])==("uname","-s")
    assert terminal.safe_argv(["systemctl","--user","is-active","starlight-llm"])
    assert terminal.safe_argv(["systemctl","--user","restart","starlight-llm"]) is None
    assert terminal.safe_argv(["nvidia-smi","--gpu-reset"]) is None

def test_approval_does_not_execute_and_expires(tmp_path,monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME",str(tmp_path))
    monkeypatch.setattr(terminal.subprocess,"run",lambda *a,**kw:pytest.fail("Unexpected command execution"))
    result=terminal.request('mkdir "My Test Folder"')
    assert result["kind"]=="approval"
    item=terminal.pending()[0]
    assert item["argv"]==["mkdir","My Test Folder"]
    assert (terminal.state_dir()/(item["id"]+".json")).stat().st_mode & 0o077==0
    assert "not executed" in terminal.render(result)
    assert terminal.cli(["approve",item["id"]])==2
    assert len(terminal.pending())==1
    assert terminal.cli(["cancel",item["id"]])==0
    assert terminal.pending()==[]

def test_model_plan_always_requires_human_review(tmp_path,monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME",str(tmp_path))
    monkeypatch.setattr(terminal,"run_read",lambda *a:pytest.fail("Model called terminal directly"))
    r=tools.execute("terminal_plan",{"command":"uname -s"},{"terminal_plan"},Path("/unused"))
    assert r["kind"]=="approval"
    assert [s["function"]["name"] for s in tools.select("terminal plan check packages")]==["terminal_plan"]
    assert not any(s["function"]["name"]=="terminal_plan" for s in tools.select("How do Linux packages work?"))

def test_direct_desktop_owner_gate(monkeypatch):
    monkeypatch.setattr(browser,"execute",lambda *a:pytest.fail("Guest opened browser"))
    monkeypatch.setattr(terminal,"request",lambda *a:pytest.fail("Guest executed command"))
    assert "local owner" in actions.dispatch("browser open example.com","other")
    assert "local owner" in actions.dispatch("terminal: uname -s","other")

def test_direct_browser_request_no_llm(monkeypatch,tmp_path):
    monkeypatch.setenv("STARLIGHT_AGENT_MODE", "legacy")
    seen=[]
    monkeypatch.setattr(browser,"execute",lambda *a:(seen.append(a) or "Opened page"))
    monkeypatch.setattr(L,"stream",lambda *a:pytest.fail("LLM called"))
    assert list(agent.generate("unused","browser open https://example.com/Case","zero_two",[],tmp_path/"history"))==["Opened page"]
    assert seen==[("open","https://example.com/Case")]

@pytest.mark.parametrize("url",["file:///etc/passwd","http://127.0.0.1","https://localhost","http://192.168.1.1","http://[::1]","https://user:secret@example.com","https://example.com:444","http://intranet.local"])
def test_nonpublic_navigation_rejected(url):
    with pytest.raises(ValueError):browser.normalize_url(url)

def test_plain_public_url():
    assert browser.normalize_url("example.com/Case")=="https://example.com/Case"

def test_invalid_command_does_not_call_model(monkeypatch,tmp_path):
    monkeypatch.setenv("STARLIGHT_AGENT_MODE", "legacy")
    monkeypatch.setattr(L,"complete",lambda *a:pytest.fail("LLM called"))
    result=list(agent.generate("unused","terminal: ls | head","moonlight",[],tmp_path/"history"))
    assert "must be run manually" in result[0]


def test_host_diagnostic_rejects_arbitrary_commands(monkeypatch):
    from desktop import terminal
    import pytest
    calls=[]
    monkeypatch.setattr(terminal,"run_read",lambda argv:calls.append(argv) or {"returncode":0,"stdout":"fixture"})
    assert terminal.host_diagnostic("memory")["scope"]=="read-only host diagnostic"
    assert calls==[("free","-h")]
    with pytest.raises(ValueError):
        terminal.host_diagnostic("free; rm -rf /")
    assert calls==[("free","-h")]


def test_host_asr_distinguishes_active_service_from_dead_worker(monkeypatch):
    import io,json
    import urllib.request
    from urllib.error import HTTPError
    from desktop import terminal
    import live_asr
    monkeypatch.setattr(live_asr,"get_asr_config",lambda:{"backend":"service","service_http":"http://127.0.0.1:8780"})
    monkeypatch.setattr(terminal,"run_read",lambda argv:{"returncode":0,"stdout":"active"})
    class Probe:
        def open(self,url,timeout):
            assert url=="http://127.0.0.1:8780/health/ready" and timeout==2
            raise HTTPError(url,503,"unavailable",{},io.BytesIO(json.dumps(
                {"state":"loading","worker_alive":False,"queue_depth":12,"private":"not returned"}).encode()))
    monkeypatch.setattr(urllib.request,"build_opener",lambda *a:Probe())
    out=terminal.host_diagnostic("asr")
    assert out["stdout"]=="active"
    assert out["decoder_readiness"]=={"state":"worker_stopped","worker_alive":False,"queue_depth":12}


def test_fixed_service_diagnostic_tuple_reaches_existing_safe_allowlist():
    from desktop import terminal
    for k in ("voice","asr","llm","tts"):
        args=terminal.HOST_READS[k]
        assert terminal.safe_argv(args)==args
        assert terminal.safe_argv(list(args))==args
    assert terminal.safe_argv(("systemctl","--user","restart","starlight-asr")) is None
