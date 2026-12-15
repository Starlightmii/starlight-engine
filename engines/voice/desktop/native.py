"""Basic desktop primitives. Input stays in argument vectors."""
import json
import re
import secrets
import select
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import tempfile
import threading
import uuid
from urllib.parse import parse_qs, urlencode, urlsplit


def _run(argv, timeout=4):
    try:
        from .applications import _env
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=_env())
    except (OSError, subprocess.SubprocessError) as exc:
        return {"error": f"{argv[0]} did not respond ({type(exc).__name__})."}
    if result.returncode:
        return {"error": result.stderr.strip()[:180] or f"{argv[0]} exited with {result.returncode}."}
    return {"output": result.stdout.strip()}


def open_web(action, value, browser=""):
    from .browser import normalize_url
    from .artifacts import is_local_file, open_file, _browser_name, _launcher, _preflight_error
    if action not in ("open", "search"):
        return _preflight_error(ValueError("Choose open or search"), "invalid_action")
    if not isinstance(value, str) or not value.strip():
        return _preflight_error(ValueError("Provide a saved HTML path, public URL, or search query"), "invalid_target")
    if action == "open" and (value.lstrip().startswith("<") or
                             value.lstrip().lower().startswith(("data:", "javascript:"))):
        return _preflight_error(ValueError("Save generated HTML with write_file, then open its returned local path; inline HTML and data URLs are not supported"),
                                "unsupported_target")
    if action == "open" and is_local_file(value):
        return open_file(value, browser)
    if action == "search":
        url = "https://duckduckgo.com/?" + urlencode({"q": value[:300]})
    else:
        try:
            url = normalize_url(value)
        except ValueError as exc:
            return _preflight_error(exc, "invalid_url")
    try:
        browser = _browser_name(browser)
    except ValueError as exc:
        return _preflight_error(exc, "invalid_browser")
    try:
        executable = _launcher(browser)
    except ValueError as exc:
        return _preflight_error(exc, "browser_not_found", browser=browser or "default")
    from .applications import _env
    env = _env()
    if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return _preflight_error(ValueError("No graphical desktop session is available"), "desktop_unavailable")
    runner = shutil.which("systemd-run", path="/usr/bin:/bin")
    argv = [executable]
    if browser in ("chrome", "chromium"):
        argv.extend(("--no-first-run", "--no-default-browser-check"))
    argv.append(url)
    if runner:
        argv = [runner, "--user", "--scope", "--quiet",
                "--unit=starlight-web-" + uuid.uuid4().hex[:12], *argv]
    result = {"website": urlsplit(url).hostname, "browser": executable.rsplit("/", 1)[-1],
              "launched": False, "execution_started": False, "verified": False}
    try:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True, env=env)
    except OSError as exc:
        return {**result, "error": "The desktop browser could not be started",
                "error_type": type(exc).__name__, "error_code": "browser_start_failed",
                "stage": "dispatch", "status": "failed"}
    result.update(launched=True, execution_started=True)
    try:
        code = process.wait(timeout=.35)
        if code:
            return {**result, "error": "The desktop browser rejected the page request; inspect the desktop before another launch",
                    "returncode": code, "stage": "launch", "retry_original": False,
                    "error_code": "browser_launch_failed", "status": "failed"}
    except subprocess.TimeoutExpired:
        pass
    return {**result, "status": "opened_request",
            "message": f"I sent {urlsplit(url).hostname} to the desktop browser."}


_PLAYER_LOCK = threading.RLock()
_PLAYER = None
_PLAYER_DIR = None
_BROWSER_PLAYER = None


def _player_rpc(command):
    endpoint = Path(_PLAYER_DIR.name) / "mpv.sock"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(.5)
            channel.connect(str(endpoint))
            channel.sendall(json.dumps({"command": command, "request_id": 1}).encode() + b"\n")
            with channel.makefile("rb") as replies:
                for _ in range(12):
                    line = replies.readline(8192)
                    if not line:
                        break
                    data = json.loads(line)
                    if data.get("request_id") == 1:
                        return data
    except (OSError, ValueError):
        pass
    return {}


def _drop_player():
    global _PLAYER, _PLAYER_DIR
    if _PLAYER is not None and _PLAYER.poll() is None:
        _PLAYER.terminate()
        try:
            _PLAYER.wait(timeout=1)
        except subprocess.TimeoutExpired:
            _PLAYER.kill()
            _PLAYER.wait(timeout=1)
    if _PLAYER_DIR is not None:
        _PLAYER_DIR.cleanup()
    _PLAYER = _PLAYER_DIR = None


def media(action, query=""):
    with _PLAYER_LOCK:
        return _media(action, query)


def _media(action, query):
    global _PLAYER, _PLAYER_DIR, _BROWSER_PLAYER
    if _PLAYER is not None and _PLAYER.poll() is not None:
        _drop_player()
    if action == "play" and query.strip():
        search = query.strip()[:200]
        radio = search.casefold() in {"a song", "some music", "something", "music"}
        source = ("https://ice5.somafm.com/groovesalad-128-mp3" if radio
                  else "ytdl://ytsearch1:" + search)
        mpv = shutil.which("mpv")
        if mpv and (radio or shutil.which("yt-dlp")):
            try:
                _drop_player()
                _PLAYER_DIR = tempfile.TemporaryDirectory(prefix="starlight-media-")
                endpoint = Path(_PLAYER_DIR.name) / "mpv.sock"
                _PLAYER = subprocess.Popen(
                    [mpv, "--no-config", "--no-video", f"--input-ipc-server={endpoint}",
                     "--", source],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                deadline = time.monotonic() + 7
                while _PLAYER.poll() is None:
                    state = _player_rpc(["get_property", "time-pos"])
                    if isinstance(state.get("data"), (int, float)) and state["data"]>0:
                        _BROWSER_PLAYER=None
                        return {"status": "playing", "query": search,
                                "source": "radio" if radio else "youtube",
                                "playback_verified":True,
                                "message": ("Playing Groove Salad on SomaFM." if radio
                                            else "MPV is playing the YouTube result.")}
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(.2)
            except OSError:
                pass
            _drop_player()
        fallback = ("https://somafm.com/groovesalad/" if radio else
                    "https://www.youtube.com/results?" + urlencode({"search_query": search}))
        result = open_web("open", fallback)
        if "error" not in result:
            result["message"] = ("The player did not start audio. I opened Groove Salad on SomaFM."
                                 if radio else "The player did not start audio. I opened YouTube results for the song.")
            result.update(status="playback_unconfirmed",playback_verified=False,source="radio" if radio else "youtube")
        return result
    if _PLAYER is not None:
        if action in ("stop", "next", "previous"):
            _drop_player()
            if action == "stop":
                return {"status": "completed", "message": "Stopped the Starlight player."}
            return {"error": "The Starlight player has one track. Ask to play another song."}
        command = (["get_property", "pause"] if action == "status" else
                   ["set_property", "pause", action == "pause"])
        result = _player_rpc(command)
        if result.get("error") == "success":
            return {"status": "completed", "action": action, "paused": result.get("data")}
        return {"error": "The Starlight player is still loading or did not respond."}
    # Control the last verified browser session rather than whichever
    # unrelated player happens to be the desktop default.
    prefix=["playerctl","--player",_BROWSER_PLAYER] if _BROWSER_PLAYER else ["playerctl"]
    result = _run([*prefix, action])
    if "error" in result:
        return result
    if action in ("play","pause","stop"):
        # MPRIS delivery is asynchronous. Wait briefly for the requested
        # state rather than treating the initial old state as a failure.
        expected={"play":{"Playing"},"pause":{"Paused"},"stop":{"Stopped","Paused"}}[action]
        deadline=time.monotonic()+2.5
        while time.monotonic()<deadline:
            observed=_run([*prefix,"status"],timeout=min(1.0,max(.05,deadline-time.monotonic()))).get("output","")
            if observed in expected:
                return {"status":"completed","action":action,"player_state":observed,
                        "playback_verified":True,"message":"The player reports "+observed.lower()+"."}
            time.sleep(.12)
        return {"status":"playback_unconfirmed","action":action,"playback_verified":False,
                "message":"The media control was sent, but the player did not confirm the requested state."}
    return {"status": "completed", "action": action, **result}


_YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")

def _browser_matches(player,browser):
    name=player.casefold()
    if not browser:return True
    if browser=="chrome":return "chrome" in name or "chromium" in name
    return browser.casefold() in name

def _youtube_player(video_id=None,browser="",deadline=None):
    deadline=deadline or time.monotonic()+3
    def run(argv):
        left=deadline-time.monotonic()
        return _run(argv,timeout=min(1.0,max(.05,left))) if left>0 else {}
    players = run(["playerctl", "--list-all"]).get("output", "")
    for player in players.splitlines()[:12]:
        if time.monotonic()>=deadline:break
        if not _browser_matches(player,browser):continue
        result = run(["playerctl", "--player", player, "metadata", "xesam:url"])
        try:
            url = urlsplit(result.get("output", ""))
        except ValueError:
            continue
        if url.hostname not in _YOUTUBE_HOSTS or url.scheme not in ("http","https"):
            continue
        current = parse_qs(url.query).get("v", [""])[0]
        if url.path=="/watch" and _VIDEO_ID.fullmatch(current) and (video_id is None or current==video_id):
            return player
        # Firefox sometimes exposes the page origin, not the watch URL, in
        # xesam:url. Only for an unspecified track may a genuine media
        # session at that origin be resumed. A named video still requires
        # an exact video ID; merely visiting YouTube is not playback.
        if video_id is None and time.monotonic()<deadline:
            title=run(["playerctl","--player",player,"metadata","xesam:title"]).get("output","").strip()
            state=run(["playerctl","--player",player,"status"]).get("output","")
            if title and title.casefold() not in ("youtube","youtube music") and state in ("Paused","Playing"):
                return player
    return None

def _play_youtube_player(player,deadline=None):
    deadline=deadline or time.monotonic()+3
    def run(argv):
        left=deadline-time.monotonic()
        return _run(argv,timeout=min(1.0,max(.05,left))) if left>0 else {}
    playing = ["playerctl", "--player", player]
    result = run([*playing, "play"])
    if "output" in result:
        previous = None
        while time.monotonic()<deadline:
            if run([*playing, "status"]).get("output") == "Playing":
                try:
                    position = float(run([*playing, "position"]).get("output", ""))
                except (TypeError, ValueError):
                    position = None
                if position is not None:
                    if previous is not None and position - previous >= .25:
                        return True
                    if previous is None or position < previous:
                        previous = position
            else:
                previous = None
            time.sleep(.15)
    return False

def _video_results(html):
    """Read actual video renderers from the public search document."""
    marker="var ytInitialData = "
    start=html.find(marker)
    if start<0:return []
    try:
        obj=json.JSONDecoder().raw_decode(html[start+len(marker):].lstrip())[0]
    except (ValueError,RecursionError):return []
    stack=[obj];out=[];seen=set();steps=0
    while stack and len(out)<8 and steps<50000:
        steps+=1;value=stack.pop()
        if isinstance(value,dict):
            renderer=value.get("videoRenderer")
            if isinstance(renderer,dict):
                ident=renderer.get("videoId","")
                if isinstance(ident,str) and _VIDEO_ID.fullmatch(ident) and ident not in seen:
                    seen.add(ident);out.append(ident)
            stack.extend(reversed(list(value.values())))
        elif isinstance(value,list):
            stack.extend(reversed(value))
    return out

def _resolve_youtube(query,deadline):
    try:
        u=urlsplit(query)
        ident=""
        if u.scheme in ("http","https") and not (u.username or u.password):
            if u.hostname in _YOUTUBE_HOSTS and u.path=="/watch":
                ident=parse_qs(u.query).get("v",[""])[0]
            elif u.hostname=="youtu.be":
                ident=u.path.strip("/")
        if _VIDEO_ID.fullmatch(ident):return ident
    except ValueError:
        pass
    # First try the installed, public yt-dlp search. Bound the whole command,
    # and explicitly avoid all configured cookies or browser credential access.
    extractor=shutil.which("yt-dlp")
    if extractor and deadline-time.monotonic()>1:
        result=_run([extractor,"--ignore-config","--no-cookies","--no-cookies-from-browser",
                     "--flat-playlist","--playlist-end","1","--socket-timeout","3",
                     "--retries","0","--print","id","--","ytsearch1:"+query],
                    timeout=min(5,deadline-time.monotonic()))
        match=result.get("output","").strip()
        if _VIDEO_ID.fullmatch(match):return match
    # If extraction failed, use only a normal public results page, not a
    # private API, account cookie, anti-bot workaround or DRM bypass.
    curl=shutil.which("curl")
    left=deadline-time.monotonic()
    if curl and left>1:
        from .applications import _env
        url="https://www.youtube.com/results?"+urlencode({"search_query":query})
        try:
            proc=subprocess.run([curl,"--disable","--proto","=https","--silent","--fail",
                                 "--connect-timeout","3","--max-time",str(min(8,left)),
                                 "--max-filesize","3000000","--user-agent","Mozilla/5.0",
                                 "--header","Accept: text/html","--",url],
                                 capture_output=True,timeout=min(9,left+.3),env=_env())
            if proc.returncode==0:
                found=_video_results(proc.stdout.decode("utf-8","replace"))
                if found:return found[0]
        except (OSError,subprocess.SubprocessError,ValueError):
            pass
    return None

# Official single-video pages. A generic random request does not need an
# extra YouTube search and must not resume a previous session or a playlist.
_FRESH_MUSIC_VIDEOS = (
    "FxzBvqY5PP0",  # Daft Punk - Digital Love
    "YF1R0hc5Q2I",  # Fleetwood Mac - Everywhere
    "djV11Xbc914",  # a-ha - Take On Me
)


def normalize_media_query(query):
    value=query.strip()[:200]
    key=" ".join(value.casefold().split())
    if key in {"random song", "a random song", "random music", "surprise me"}:
        return "random song"
    generic={"","song","a song","any song","music","any music","some music","something"}
    return "" if key in generic else value

def youtube(query="",browser=""):
    """Play from YouTube using public search and the user's normal browser."""
    global _BROWSER_PLAYER
    query=normalize_media_query(query)
    deadline=time.monotonic()+20
    # Start is distinct from resume. Smaller models legitimately omit the
    # query for a random pick; never hijack a paused browser session here.
    video_id=(secrets.choice(_FRESH_MUSIC_VIDEOS) if query in {"", "random song"}
              else _resolve_youtube(query,min(deadline-5,time.monotonic()+12)))
    if not video_id:
        result=open_web("open","https://www.youtube.com/results?"+urlencode({"search_query":query}),browser)
        result.update(source="youtube",playback_verified=False)
        if "error" not in result:
            result.update(status="search_opened",
                          message="I opened YouTube results for "+query+". Playback has not started.")
        return result
    result=open_web("open","https://www.youtube.com/watch?"+urlencode({"v":video_id,"autoplay":1}),browser)
    result.update(source="youtube",video_id=video_id,playback_verified=False)
    if "error" in result:return result
    while time.monotonic()<deadline:
        player=_youtube_player(video_id,browser,deadline=min(deadline,time.monotonic()+1.5))
        if player and _play_youtube_player(player,min(deadline,time.monotonic()+2)):
            with _PLAYER_LOCK:
                _drop_player()
                _BROWSER_PLAYER=player
            result.update(status="playing",playback_verified=True,
                          message="YouTube is playing in your browser.")
            return result
        time.sleep(.25)
    result.update(status="playback_unconfirmed",
                  message="I sent the video link to the browser, but could not verify YouTube playback.")
    return result


def youtube_public_video(query):
    """Resolve one public title, and fetch YouTube's bounded oEmbed metadata."""
    video_id=_resolve_youtube(query[:200],time.monotonic()+12)
    curl=shutil.which("curl")
    if not video_id or not curl:return None
    url="https://www.youtube.com/watch?v="+video_id
    request="https://www.youtube.com/oembed?"+urlencode({"url":url,"format":"json"})
    from .applications import _env
    try:
        out=subprocess.run([curl,"--disable","--proto","=https","--fail","--silent",
            "--connect-timeout","3","--max-time","7","--max-filesize","9000","--",request],
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=_env(),timeout=9)
        if out.returncode or len(out.stdout)>9000:return None
        data=json.loads(out.stdout)
        title,author=data.get("title"),data.get("author_name")
        if not isinstance(title,str) or not isinstance(author,str):return None
        return {"url":url,"title":title[:250],"author":author[:120]}
    except (OSError,ValueError,AttributeError,subprocess.SubprocessError):
        return None

_MANAGED_YT = None

def youtube_background_script(url):
    """Run only Starlight's reviewed player with a validated public watch ID."""
    global _MANAGED_YT
    if "://" not in url:
        query=url.strip()
        if not query or len(query)>160:
            return {"error":"Choose a charted song title and artist, or give its exact YouTube URL."}
        matched=_resolve_youtube(query,time.monotonic()+12)
        if not matched:
            return {"error":"Public YouTube search did not return a playable match for that title."}
        url="https://www.youtube.com/watch?v="+matched
    try:
        u=urlsplit(url)
        params=parse_qs(u.query)
        if (u.scheme!="https" or u.netloc!="www.youtube.com" or u.path!="/watch"
                or set(params)!={"v"} or u.fragment or len(params["v"])!=1):
            raise ValueError()
        video_id=params["v"][0]
        if not _VIDEO_ID.fullmatch(video_id):raise ValueError()
    except (ValueError,KeyError):
        return {"error":"Use an exact public https://www.youtube.com/watch?v=ID URL."}
    from .applications import _env
    player_script=Path(__file__).resolve().parents[3]/"scripts"/"starlight_youtube_play.py"
    if not player_script.is_file():
        return {"error":"The managed YouTube script is not installed."}
    with _PLAYER_LOCK:
        if _MANAGED_YT is not None and _MANAGED_YT.poll() is None:
            return {"error":"A managed background track is already running."}
        try:
            child=subprocess.Popen([sys.executable,str(player_script),"--video-id",video_id,"--background"],
                stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=True,env=_env())
            _MANAGED_YT=child
        except OSError:
            return {"error":"Could not start the managed YouTube player."}
    try:
        readable=select.select([child.stdout],[],[],48)[0]
        line=child.stdout.readline(512).decode("utf-8",errors="replace").strip() if readable else ""
    finally:
        child.stdout.close()
    if line.startswith("Verified background playback: "+url+" (") and child.poll() is None:
        return {"status":"playing","source":"youtube","video_id":video_id,"browser":"managed Chromium",
                "playback_verified":True,"message":"YouTube playback started in the managed background browser: "+url+""}
    if child.poll() is None:
        child.terminate()
        try:child.wait(timeout=2)
        except subprocess.TimeoutExpired:child.kill();child.wait(timeout=2)
    return {"status":"playback_unconfirmed","source":"youtube","video_id":video_id,"playback_verified":False,
            "message":"The managed script did not verify unmuted background playback."}


def terminal_program(program):
    from .applications import _env, _windows
    # Use system packages with a known interactive console interface.
    if program != "tty-clock":
        return {"error": "This launcher supports tty-clock. Use the workspace shell for other programs."}
    executable = shutil.which(program)
    terminal = shutil.which("kitty")
    if not executable or not terminal:
        return {"error": "Install tty-clock and Kitty or launch graphical Clocks instead."}
    try:
        proc = subprocess.Popen([terminal, "--class", "starlight-terminal-clock", "--title", "Terminal Clock", executable, "-c"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True, env=_env())
        try:
            if proc.wait(timeout=.4):
                return {"error": "The terminal clock exited during startup."}
        except subprocess.TimeoutExpired:
            pass
    except OSError:
        return {"error": "Could not launch the terminal clock."}
    for _ in range(8):
        windows = _windows()
        if windows is None:
            break
        if any(row.get("mapped") and row.get("class") == "starlight-terminal-clock"
               for row in windows if isinstance(row, dict)):
            return {"status": "opened", "application": "Terminal Clock", "window_verified": True}
        time.sleep(.15)
    return {"status": "launch_requested", "application": "Terminal Clock",
            "message": "The tty-clock launch was requested in Kitty."}
