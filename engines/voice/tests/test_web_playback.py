"""No desktop, network media or user browser. Private protocol fixtures only."""
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from brain import universal as U
from desktop import access, browser, native, web_playback as playback
from test_universal_agent import Fake, call, final, generate, isolated


URL="https://example.org/watch?v=one&list=two"


@pytest.fixture
def session(monkeypatch,isolated):
    access.set_mode("system")
    state=SimpleNamespace(time=0,launches=[],plays=[],status="Playing",player="chromium.instance1",
                          url=URL,moving=True,available=True)
    monkeypatch.setattr(playback,"time",SimpleNamespace(monotonic=lambda:state.time,
                    sleep=lambda t:setattr(state,"time",state.time+t)))
    monkeypatch.setattr(playback,"shutil",SimpleNamespace(which=lambda *a,**kw:"/usr/bin/playerctl"))
    def run(argv,timeout):
        if "--list-all" in argv:
            return {"output":state.player if state.available else ""}
        if "play" in argv:
            state.plays.append(argv[2])
            state.status="Playing"
            return {"output":""}
        position=int(state.time*1000000) if state.moving else 300000
        return {"output":f"{state.status}\t{position}\t{state.url}"}
    def open_web(action,url,browser):
        state.launches.append((action,url,browser))
        state.available=True
        return {"launched":True,"status":"opened_request","execution_started":True,"message":"Browser requested."}
    monkeypatch.setattr(native,"_run",run)
    monkeypatch.setattr(native,"open_web",open_web)
    return state


def play(browser="default",cancelled=lambda:False,**kw):
    return playback.play(URL,browser,cancelled=cancelled,timeout=.9,**kw)


def test_resume_exact_paused_page_only_once(session):
    session.status="Paused"
    assert play("chrome")["playback_verified"]
    assert not session.launches and session.plays==[session.player]


def test_launch_once_and_observe_advancing_position(session):
    session.available=False
    assert play()["playback_verified"]
    assert session.launches==[("open",URL,"default")] and not session.plays


@pytest.mark.parametrize("other",["https://example.org/watch?v=two&list=one",
                                  "https://example.org/watch?list=two&v=one",
                                  "https://example.org/watch?v=one&list=two#t=30",
                                  "https://other.example.org/watch?v=one&list=two"])
def test_unrelated_player_never_resumed_or_mistaken_for_requested_page(session,other):
    session.status="Paused"
    session.url=other
    assert not play()["playback_verified"]
    assert not session.plays and len(session.launches)==1


@pytest.mark.parametrize("bad",["one.html","file:///tmp/demo.html","https://localhost",
                               "https://user:pass@example.org","https://@example.org","http://127.0.0.1",
                               "https://example.org\\@example.org","/tmp/example.html","example.com"])
def test_only_explicit_public_pages(session,bad):
    r=playback.play(bad,"default",cancelled=lambda:False)
    assert r["execution_started"] is False and not session.launches and not session.plays


def test_stalled_position_and_other_browser_are_unconfirmed(session):
    session.moving=False
    assert play()["status"]=="playback_unconfirmed"
    assert not session.launches
    session.moving=True
    assert not play("firefox")["playback_verified"]
    assert session.launches==[("open",URL,"firefox")]


def test_permission_or_cancel_before_launch(session):
    session.available=False
    assert not play(cancelled=lambda:True)["execution_started"]
    access.set_mode("ask")
    assert not play()["execution_started"] and not session.launches


def test_unconfirmed_play_stops_batch_before_a_second_action(session,monkeypatch,tmp_path):
    session.available=False
    session.moving=False
    choice=call("open_web",{"action":"play","browser":"default","value":URL},"one")
    choice["message"]["tool_calls"]+=call("open_web",{"action":"open","browser":"firefox","value":URL},"two")["message"]["tool_calls"]
    model=Fake(choice,final("Music is playing."))
    result=generate(monkeypatch,tmp_path,model,"Play this page")
    assert "confirm playback" in result
    assert U.last_meta()["outcome"]=="partial" and len(model.requests)==len(session.launches)==1


def test_open_then_play_never_launches_twice(session,monkeypatch,tmp_path):
    session.available=False
    session.moving=False
    session.url="https://example.org/unrelated"
    model=Fake(call("open_web",{"action":"open","browser":"default","value":URL},"one"),
               call("open_web",{"action":"play","browser":"default","value":URL},"two"))
    generate(monkeypatch,tmp_path,model)
    assert len(session.launches)==1 and U.last_meta()["outcome"]=="partial"


def test_private_dbus_protocol(tmp_path):
    python="/usr/bin/python3"
    if not all(shutil.which(item) for item in ("dbus-run-session","playerctl",python)):
        pytest.skip("MPRIS tools unavailable")
    if subprocess.run([python,"-c","import dbus,gi"],capture_output=True).returncode:
        pytest.skip("System D-Bus fixture dependencies unavailable")
    script=Path(__file__).with_name("mpris_fixture.py")
    env={"STARLIGHT_MPRIS_FIXTURE":"private-bus","HOME":str(tmp_path),
         "PATH":"/usr/bin:/bin","PYTHONPATH":str(script.parents[1])}
    r=subprocess.run(["dbus-run-session","--",python,str(script)],capture_output=True,
                     text=True,env=env,timeout=10)
    assert r.returncode==0, r.stderr
    assert "advancing position verified" in r.stdout


def test_filtered_links_wait_for_delayed_result_and_keep_correct_target(tmp_path):
    b=browser.FullManagedBrowser()
    if not b.available():pytest.skip("Isolated Chrome unavailable")
    page=tmp_path/"page.html"
    page.write_text("""<html><body><a href="https://other.example">Header</a>
      <a style="display:none" href="https://example.org/watch?fake">Hidden</a>
      <script>setTimeout(()=>{let a=document.createElement('a');a.href='https://example.org/watch?a=1&b=2';
      a.textContent='Real entry';document.body.appendChild(a)}, 300)</script></body></html>""")
    try:
        assert b.action("open",str(page),cwd=tmp_path)["verified"]
        r=b.action("links","/watch?",cwd=tmp_path)
        assert r["link_count"]==1 and "Real entry | https://example.org/watch?a=1&b=2" in r["result"]
        assert b.last_links[2]==[("Real entry","https://example.org/watch?a=1&b=2")]
        assert "Hidden" not in r["result"]
    finally:b.close()
