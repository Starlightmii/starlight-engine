"""Native desktop application resolution and launch; no real GUI side effects."""
from pathlib import Path
from types import SimpleNamespace
import pytest
from desktop import applications as A
from brain import universal as U, memory

@pytest.fixture
def vlc(monkeypatch):
    app=A.App("vlc","VLC media player","Media player",Path("/usr/share/applications/vlc.desktop"),("vlc",),("vlc","VLC media player","Media player"))
    manager=A.App("thunar","Thunar File Manager","File Manager",Path("/usr/share/applications/thunar.desktop"),("thunar",),("thunar","Thunar File Manager","File Manager"))
    monkeypatch.setattr(A,"installed",lambda:[app,manager])
    return app

def test_resolution_uses_installed_names(vlc):
    assert A.find("VLC media player")["applications"][0]["id"]=="vlc"
    assert A.find("vlc.desktop")["applications"][0]["id"]=="vlc"
    assert A.find("file manager")["applications"][0]["id"]=="thunar"
    assert A.find("vlc")["status"]=="lookup_only"
    assert not A.find("not installed")["applications"]

def test_application_name_not_shell_or_path(vlc):
    for name in ("/usr/bin/vlc","../evil.desktop","evil\\file","vlc\nrm"):
        with pytest.raises(ValueError): A.launch(name)
    assert "error" in A.launch("vlc; echo bad")

def test_ambiguous_lookup_never_launches(vlc,monkeypatch):
    app2=A.App("other","Other Media Player","Media player",Path("/usr/share/applications/other.desktop"),("other",),("other","Media player"))
    monkeypatch.setattr(A,"installed",lambda:[vlc,app2])
    monkeypatch.setattr(A,"_windows",lambda:pytest.fail("must resolve before touching desktop"))
    r=A.launch("Media player")
    assert "Ambiguous" in r["error"] and len(r["applications"])==2

def test_existing_window_focus_without_duplicate(vlc,monkeypatch):
    w={"class":"vlc","mapped":True,"address":"0x123","pid":123}
    monkeypatch.setattr(A,"_windows",lambda:[w])
    monkeypatch.setattr(A,"_focus",lambda win:win==w)
    monkeypatch.setattr(A.subprocess,"run",lambda *a,**k:pytest.fail("duplicate launch"))
    r=A.launch("vlc")
    assert r["status"]=="already_open" and r["window_verified"] and r["focused"]

def test_launch_uses_fixed_argv_and_window_evidence(vlc,monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY","wayland-1")
    monkeypatch.setenv("SECRET_TEST_TOKEN","do-not-forward")
    monkeypatch.setattr(A,"_trusted",lambda p:True)
    windows=iter([[],[{"class":"vlc","mapped":True,"pid":456}]])
    monkeypatch.setattr(A,"_windows",lambda:next(windows))
    def run(argv,**kw):
        assert argv[:4]==["/usr/bin/systemd-run","--user","--scope","--quiet"]
        assert argv[-3:]==["/usr/bin/gio","launch",str(vlc.path)]
        assert "SECRET_TEST_TOKEN" not in kw["env"]
        assert "shell" not in kw
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(A.subprocess,"run",run)
    r=A.launch("vlc")
    assert r["status"]=="opened" and r["window_verified"] and r["pid"]==456

def test_no_display_and_unknown_app(vlc,monkeypatch):
    monkeypatch.setattr(A,"_windows",lambda:None)
    monkeypatch.delenv("DISPLAY",raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY",raising=False)
    assert "No graphical" in A.launch("vlc")["error"]
    assert "No matching" in A.launch("missing app")["error"]

def test_launch_without_window_is_not_success(vlc,monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY","wayland-1")
    monkeypatch.setattr(A,"_trusted",lambda p:True)
    monkeypatch.setattr(A,"_windows",lambda:None)
    monkeypatch.setattr(A.subprocess,"run",lambda *a,**k:SimpleNamespace(returncode=0))
    r=A.launch("vlc")
    assert r["status"]=="launch_requested" and not r["window_verified"]

def test_native_catalog_dispatch_and_history_filter(vlc,monkeypatch,tmp_path):
    U.reset_meta()
    monkeypatch.setattr(A,"launch",lambda app:{"application":app,"status":"opened","window_verified":True})
    r=U.execute("launch_app",{"application":"vlc"},tmp_path/"history","moonlight")
    assert r["window_verified"] and U.last_meta()["private"]
    with pytest.raises(ValueError):
        U.validate("launch_app",{"application":"vlc","args":"--anything"})
    assert memory.bad_reply("I don't have a direct way to launch applications on your system from here.")

def test_slow_cold_start_waits_for_window(vlc,monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY","wayland-1")
    monkeypatch.setattr(A,"_trusted",lambda p:True)
    monkeypatch.setattr(A.subprocess,"run",lambda *a,**k:SimpleNamespace(returncode=0))
    now=[0.]
    monkeypatch.setattr(A.time,"monotonic",lambda:now[0])
    monkeypatch.setattr(A.time,"sleep",lambda s:now.__setitem__(0,now[0]+s))
    monkeypatch.setattr(A,"_windows",lambda:[{"class":"vlc","mapped":True,"pid":456}] if now[0]>=6 else [])
    r=A.launch("vlc")
    assert r["status"]=="opened" and r["window_verified"] and now[0]>=6

def test_reviewed_host_script_is_not_executed_automatically(tmp_path,monkeypatch):
    from desktop import terminal as T
    monkeypatch.setenv("XDG_STATE_HOME",str(tmp_path))
    monkeypatch.setattr(T.subprocess,"run",lambda *a,**k:pytest.fail("Unapproved execution"))
    cmd="printf '%s\\n' hello | wc -l\nprintf done"
    r=T.request_script(cmd)
    assert r["shell_review"] and r["kind"]=="approval"
    assert T.pending()[0]["argv"][-1]==cmd
    assert T.pending()[0]["argv"][1]=="--no-new-privs"
    assert T.result_status(r["id"])["status"]=="awaiting_approval"
    assert "not executed" in T.render(r)
    assert T.cli(["approve",r["id"]])==2
    assert T.cli(["cancel",r["id"]])==0
    assert T.result_status(r["id"])["status"]=="cancelled"

def test_host_receipt_is_actual_exit_status(tmp_path,monkeypatch):
    from desktop import terminal as T
    monkeypatch.setenv("XDG_STATE_HOME",str(tmp_path))
    item=T.request_script("printf hello")
    monkeypatch.setattr(T.sys.stdin,"isatty",lambda:True)
    monkeypatch.setattr(T.sys.stdout,"isatty",lambda:True)
    monkeypatch.setattr("builtins.input",lambda prompt:"RUN "+item["id"])
    seen=[]
    def run(argv,**kwargs):
        seen.append(argv)
        return SimpleNamespace(returncode=7)
    monkeypatch.setattr(T.subprocess,"run",run)
    assert T.cli(["approve",item["id"]])==7
    assert seen[0][-1]=="printf hello"
    assert T.result_status(item["id"])["returncode"]==7
    assert T.result_status(item["id"])["status"]=="failed"
    assert not T.pending()


def test_observation_omits_titles_and_unmapped_windows(monkeypatch):
    monkeypatch.setattr(A, "_windows", lambda: [
        {"class": "vlc", "mapped": True, "workspace": {"id": 1}, "title": "Private title"},
        {"class": "other", "mapped": False},
    ])
    assert A.observe() == {"windows": [{"application": "vlc", "workspace": 1}], "total": 1}


def test_close_rechecks_window_and_preserves_other_windows(vlc, monkeypatch):
    target = {"class": "vlc", "mapped": True, "address": "0x123"}
    other = {"class": "thunar", "mapped": True, "address": "0xa14"}
    windows = iter([[target, other], [other]])
    monkeypatch.setattr(A, "_windows", lambda: next(windows))

    def dispatch(argv, **kwargs):
        assert argv == ["/usr/bin/hyprctl", "dispatch", "closewindow", "address:0x123"]
        return SimpleNamespace(stdout="ok\n", returncode=0)

    monkeypatch.setattr(A.subprocess, "run", dispatch)
    assert A.close("vlc") == {"application": vlc.name, "status": "closed", "closed": True}


def test_close_requires_unambiguous_window(vlc, monkeypatch):
    monkeypatch.setattr(A, "_windows", lambda: [
        {"class": "vlc", "mapped": True, "address": "0x100"},
        {"class": "vlc", "mapped": True, "address": "0x200"},
    ])
    monkeypatch.setattr(A.subprocess, "run", lambda *a, **k: pytest.fail("must not close either"))
    assert "multiple windows" in A.close("vlc")["error"]


def test_live_event_parser_keeps_only_window_metadata():
    from desktop.observer import parse_event

    assert parse_event("openwindow>>0123,1,org.gnome.Clocks,Private, title") == {
        "kind": "opened", "application": "org.gnome.Clocks",
    }
    assert parse_event("closewindow>>0123") == {"kind": "closed"}
    assert parse_event("workspacev2>>2,Private workspace") == {
        "kind": "workspace", "workspace": 2,
    }
    assert parse_event("activewindow>>browser,Private title") is None


def test_native_access_requires_review_in_ask_mode(monkeypatch, tmp_path):
    from desktop import access, native, terminal

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    access.set_mode("ask")
    monkeypatch.setattr(native, "open_web", lambda *_: pytest.fail("browser executed"))
    U.reset_meta()
    result = U.execute("open_web", {"action": "open", "value": "youtube.com"}, None, "moonlight")
    assert result["kind"] == "approval"
    assert "youtube.com" in terminal.pending()[0]["command"]


def test_native_access_allows_scoped_browser_in_full_mode(monkeypatch, tmp_path):
    from desktop import access, native

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    access.set_mode("full")
    monkeypatch.setattr(native, "open_web", lambda action, value, browser: {"website": value})
    U.reset_meta()
    assert U.execute("open_web", {"action": "open", "value": "youtube.com"}, None, "moonlight") == {
        "website": "youtube.com",
    }


def test_conversation_desktop_permission_expires(monkeypatch, tmp_path):
    from desktop import access

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(access.time, "time", lambda: 100)
    access.set_mode("conversation")
    assert access.mode() == "conversation"
    monkeypatch.setattr(access.time, "time", lambda: 100 + access.SESSION_SECONDS)
    assert access.mode() == "ask"


def test_generic_music_request_uses_verified_player_args(monkeypatch):
    from desktop import native

    monkeypatch.setattr(native.shutil, "which", lambda name: "/usr/bin/" + name)
    def popen(argv, **kwargs):
        assert argv[:3] == ["/usr/bin/mpv", "--no-config", "--no-video"]
        assert argv[3].startswith("--input-ipc-server=")
        assert argv[4:] == ["--", "https://ice5.somafm.com/groovesalad-128-mp3"]
        return SimpleNamespace(poll=lambda: None, terminate=lambda: None, wait=lambda **_: 0)
    monkeypatch.setattr(native.subprocess, "Popen", popen)
    monkeypatch.setattr(native, "_player_rpc", lambda _: {"data": 0.5})
    try:
        assert native.media("play", "a song")["status"] == "playing"
    finally:
        native._drop_player()

def test_public_youtube_result_parser():
    from desktop import native
    import json
    page="var ytInitialData = "+json.dumps({"items":[
        {"videoRenderer":{"videoId":"abc123DEF45"}},
        {"videoRenderer":{"videoId":"bad id"}},
        {"videoRenderer":{"videoId":"abc123DEF45"}},
        {"videoRenderer":{"videoId":"ZYX987wvu65"}}]})+";"
    assert native._video_results(page)==["abc123DEF45","ZYX987wvu65"]
    assert native._video_results("sign in to continue")==[]

def test_youtube_named_search_never_substitutes_radio_or_other_browser(monkeypatch):
    from desktop import native
    seen=[]
    monkeypatch.setattr(native,"_resolve_youtube",lambda query,deadline:None)
    monkeypatch.setattr(native,"open_web",lambda action,url,browser:(seen.append((action,url,browser)) or {"status":"opened_request"}))
    r=native.youtube("lofi music","firefox")
    assert r["source"]=="youtube" and not r["playback_verified"]
    assert r["status"]=="search_opened"
    assert seen[0][2]=="firefox" and "youtube.com/results?search_query=lofi+music" in seen[0][1]

@pytest.mark.parametrize("query", ["random song", ""])
def test_random_song_opens_exactly_one_fresh_video_without_search_or_resume(monkeypatch, query):
    from desktop import native

    seen = []
    assert native.normalize_media_query("A random song") == "random song"
    assert native.normalize_media_query("some music") == ""
    monkeypatch.setattr(native.secrets, "choice", lambda items: items[0])
    monkeypatch.setattr(native, "_resolve_youtube",
                        lambda *a, **kw: pytest.fail("Known video IDs do not need public search"))
    now = [1.0]
    monkeypatch.setattr(native.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(native.time, "sleep", lambda n: now.__setitem__(0, now[0] + n))

    def observe(video_id, browser, deadline):
        assert video_id == native._FRESH_MUSIC_VIDEOS[0]
        assert browser == "chromium"
        return None

    monkeypatch.setattr(native, "_youtube_player", observe)
    monkeypatch.setattr(native, "open_web",
                        lambda action, url, browser: (seen.append((action,url,browser)) or
                         {"status": "opened_request", "browser": browser}))

    result = native.youtube(query, "chromium")

    assert seen == [("open", "https://www.youtube.com/watch?v=FxzBvqY5PP0&autoplay=1", "chromium")]
    assert result["browser"] == "chromium"
    assert result["status"] == "playback_unconfirmed"
    assert result["playback_verified"] is False


def test_youtube_resume_only_matching_player(monkeypatch):
    from desktop import native
    def run(argv,timeout=1):
        if "--list-all" in argv:return {"output":"firefox\nchromium\nvlc"}
        if "firefox" in argv:return {"output":"https://example.com/watch?v=abc123DEF45"}
        if "chromium" in argv:return {"output":"https://www.youtube.com/watch?v=abc123DEF45"}
        return {"output":"file:///home/user/music.mp3"}
    monkeypatch.setattr(native,"_run",run)
    assert native._youtube_player(browser="firefox") is None
    assert native._youtube_player(browser="chromium")=="chromium"
    assert native._youtube_player("ZYX987wvu65") is None

def test_media_controls_prefer_verified_browser_player(monkeypatch):
    from desktop import native
    monkeypatch.setattr(native,"_PLAYER",None)
    monkeypatch.setattr(native,"_BROWSER_PLAYER","firefox")
    seen=[]
    def run(argv,timeout=1):
        seen.append(argv)
        return {"output":"Paused" if argv[-1]=="status" else ""}
    monkeypatch.setattr(native,"_run",run)
    result=native.media("pause")
    assert result["playback_verified"] and result["player_state"]=="Paused"
    assert all(argv[:3]==["playerctl","--player","firefox"] for argv in seen)

def test_media_control_waits_for_async_player_state(monkeypatch):
    from desktop import native
    monkeypatch.setattr(native,"_PLAYER",None)
    monkeypatch.setattr(native,"_BROWSER_PLAYER","firefox")
    statuses=iter(["Playing","Playing","Paused"])
    monkeypatch.setattr(native,"_run",lambda argv,timeout=1:{"output":next(statuses) if argv[-1]=="status" else ""})
    monkeypatch.setattr(native.time,"sleep",lambda _:None)
    r=native.media("pause")
    assert r["playback_verified"] and r["player_state"]=="Paused"

def test_firefox_origin_only_youtube_session_can_resume_any_song(monkeypatch):
    from desktop import native
    def run(argv,timeout=1):
        if "--list-all" in argv:return {"output":"firefox"}
        if argv[-1]=="xesam:url":return {"output":"https://www.youtube.com/"}
        if argv[-1]=="xesam:title":return {"output":"Example music track"}
        if argv[-1]=="status":return {"output":"Paused"}
        return {"error":"Unknown"}
    monkeypatch.setattr(native,"_run",run)
    assert native._youtube_player()=="firefox"
    assert native._youtube_player("abc123DEF45") is None

def test_youtube_origin_without_media_title_is_not_a_playable_session(monkeypatch):
    from desktop import native
    def run(argv,timeout=1):
        if "--list-all" in argv:return {"output":"firefox"}
        if argv[-1]=="xesam:url":return {"output":"https://www.youtube.com/"}
        if argv[-1]=="xesam:title":return {"output":"YouTube"}
        if argv[-1]=="status":return {"output":"Paused"}
        return {"error":"Unknown"}
    monkeypatch.setattr(native,"_run",run)
    assert native._youtube_player() is None

def test_exact_youtube_url_does_not_require_search(monkeypatch):
    from desktop import native
    monkeypatch.setattr(native,"_run",lambda *_a,**_kw:pytest.fail("Do not search a known exact URL"))
    assert native._resolve_youtube("https://www.youtube.com/watch?v=abc123DEF45",native.time.monotonic()+4)=="abc123DEF45"
    assert native._resolve_youtube("https://youtu.be/ZYX987wvu65",native.time.monotonic()+4)=="ZYX987wvu65"


@pytest.mark.parametrize("positions,verified", [(["1.0", "1.1", "1.4"], True), (["2.0"], False), ([""], False)])
def test_youtube_playing_needs_advancing_position(monkeypatch, positions, verified):
    from desktop import native
    ticks = iter(positions)
    last = positions[-1]
    now = [10.0]

    def run(argv, timeout=1):
        if argv[-1] == "status":
            return {"output": "Playing"}
        if argv[-1] == "position":
            return {"output": next(ticks, last)}
        return {"output": ""}

    monkeypatch.setattr(native, "_run", run)
    monkeypatch.setattr(native.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(native.time, "sleep", lambda sec: now.__setitem__(0, now[0] + sec))
    assert native._play_youtube_player("chromium", deadline=10.8) is verified
