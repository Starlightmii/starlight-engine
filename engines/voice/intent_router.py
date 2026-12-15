"""Intent router — simple commands never touch the LLM.

Google Live / GPT Voice pattern: imperative commands (play song, open app,
volume, time) execute LOCALLY in <200ms with a short in-persona confirmation.
Complex tasks (code, research, multi-step) are delegated to the pi/prime-agent
CLIs in the background. Everything else falls through to the LLM.

Returns IntentResult(action="local"|"agent"|"none", reply=..., detail=...).
"""
import os
import re
import shlex
import subprocess
import logging

logger = logging.getLogger("moonlight.intent")

PLAYERCTL = "playerctl"
PI_BIN = os.path.expanduser("~/.npm-global/bin/pi")
PRIME_BIN = os.path.expanduser("~/.npm-global/bin/prime-agent")


class IntentResult:
    def __init__(self, action: str, reply: str = "", detail: str = "", intent: str = ""):
        self.action = action      # "local" | "agent" | "none"
        self.reply = reply        # what the persona should say
        self.detail = detail      # extra info (e.g. agent output path)
        self.intent = intent


def _run(cmd: list, timeout: int = 8) -> "tuple[int, str]":
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip()
    except Exception as e:
        return -1, str(e)


def _ack(persona: str, text_local: str, text_agent: str) -> str:
    return text_local if persona == "moonlight" else text_agent


# ── Local intents ────────────────────────────────────────

def _intent_playback(text: str, persona: str) -> "IntentResult | None":
    """play / pause / next / previous / resume via playerctl."""
    if re.search(r"\b(pause|stop)( the)? (music|song|playback)?\b", text):
        rc, _ = _run([PLAYERCTL, "pause"])
        ok = rc == 0
        return IntentResult("local",
            _ack(persona, "Paused.", "Paused it, darling~.") if ok
            else _ack(persona, "Nothing was playing.", "Nothing's playing, darling."),
            intent="pause")
    if re.search(r"\b(resume|unpause|continue)( the)? (music|song|playback)?\b", text) or \
       re.search(r"^(play|resume)$", text):
        rc, _ = _run([PLAYERCTL, "play"])
        ok = rc == 0
        return IntentResult("local",
            _ack(persona, "Resuming.", "Back on, darling~!") if ok
            else _ack(persona, "Nothing to resume.", "Nothing to resume~."),
            intent="resume")
    if re.search(r"\bnext( song| track)?\b|\bskip( this| the)? (song|track)?\b", text):
        rc, _ = _run([PLAYERCTL, "next"])
        return IntentResult("local",
            _ack(persona, "Next track.", "Skipping~!") if rc == 0
            else _ack(persona, "Couldn't skip.", "Couldn't skip, sorry~."),
            intent="next")
    if re.search(r"\b(previous|last) (song|track)\b|\bgo back( a)? (song|track)?\b", text):
        rc, _ = _run([PLAYERCTL, "previous"])
        return IntentResult("local",
            _ack(persona, "Previous track.", "Going back~!") if rc == 0
            else _ack(persona, "Couldn't go back.", "Couldn't go back~."),
            intent="previous")
    # "play <song>" → try playerctl play first; real search needs Spotify skill
    m = re.search(r"\bplay (?:some |the )?(.+)$", text)
    if m:
        query = m.group(1).strip(" .!?")
        # Try MPRIS play first (resume current)
        rc, _ = _run([PLAYERCTL, "play"])
        return IntentResult("local",
            _ack(persona, f"Playing.", f"On it, darling~!") if rc == 0
            else _ack(persona, "I couldn't start playback.", "Playback didn't start, sorry~."),
            detail=f"query={query}", intent="play")
    return None


def _intent_open(text: str, persona: str) -> "IntentResult | None":
    """open <app|url|file> via xdg-open / known app launchers."""
    m = re.match(r"^(?:please\s+)?open (up )?(.+)$", text)
    if not m:
        return None
    target = m.group(2).strip(" .!?")
    low = target.lower()
    # ASR noise cleanup (2026-08-18): "open spotify mode" / "open spotify app"
    # — trailing filler words used to break the exact-match and fall through
    # to open_unknown. Strip them before matching.
    for _filler in (" mode", " app", " application", " please", " now",
                    " for me", " the app"):
        if low.endswith(_filler):
            low = low[: -len(_filler)].strip()
            target = target[: -len(_filler)].strip()

    # Known apps → direct launch
    APPS = {
        "firefox": ["firefox"],
        "chrome": ["google-chrome-stable"],
        "chromium": ["chromium"],
        "terminal": ["foot"],
        "foot": ["foot"],
        "files": ["thunar"],
        "file manager": ["thunar"],
        "thunar": ["thunar"],
        "editor": ["code"],
        "vs code": ["code"],
        "vscode": ["code"],
        "obsidian": ["obsidian"],
        "spotify": ["spotify"],
        "settings": ["gnome-control-center"],
    }
    for name, cmd in APPS.items():
        # Fuzzy match (2026-08-18): exact, "the <app>", or "<app> ..." prefix —
        # so "open spotify mode" still opens Spotify.
        if low == name or low.startswith(f"the {name}") or low.startswith(name):
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return IntentResult("local",
                    _ack(persona, f"Opening {name}.", f"Opening {name}, darling~!"),
                    intent="open_app")
            except Exception as e:
                return IntentResult("local",
                    _ack(persona, f"Couldn't open {name}.", f"Couldn't open {name}, sorry~."),
                    intent="open_app")

    # URL
    if re.match(r"^(https?://|www\.)", low) or "." in low and " " not in low:
        url = target if target.startswith("http") else f"https://{target}"
        try:
            subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return IntentResult("local",
                _ack(persona, "Opening it.", "Opening it, darling~!"), intent="open_url")
        except Exception:
            return IntentResult("local",
                _ack(persona, "Couldn't open that.", "Couldn't open that~."), intent="open_url")

    # File path (exists?)
    path = os.path.expanduser(target)
    if os.path.exists(path):
        try:
            subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return IntentResult("local",
                _ack(persona, "Opening it.", "Opening it, darling~!"), intent="open_file")
        except Exception:
            pass
    return IntentResult("local",
        _ack(persona, f"I'm not sure how to open {target}.", f"Not sure how to open {target}, darling."),
        intent="open_unknown")


def _intent_volume(text: str, persona: str) -> "IntentResult | None":
    if re.search(r"\bvolume up\b|\blouder\b|\bturn (it|the volume) up\b", text):
        rc, _ = _run([PLAYERCTL, "volume", "0.1+"])
        return IntentResult("local",
            _ack(persona, "Louder.", "Turning it up~!"), intent="volume_up")
    if re.search(r"\bvolume down\b|\bquieter\b|\bsofter\b|\bturn (it|the volume) down\b", text):
        rc, _ = _run([PLAYERCTL, "volume", "0.1-"])
        return IntentResult("local",
            _ack(persona, "Quieter.", "Turning it down~."), intent="volume_down")
    if re.search(r"\bmute\b", text):
        rc, _ = _run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"])
        return IntentResult("local",
            _ack(persona, "Toggled mute.", "Mute toggled~."), intent="mute")
    return None


def _intent_time(text: str, persona: str) -> "IntentResult | None":
    if re.search(r"\bwhat time is it\b|\bwhat('s| is) the time\b|\bwhat is time\b|\btell me the time\b|\bcurrent time\b|\btime now\b", text):
        from datetime import datetime
        now = datetime.now().strftime("%I:%M %p")
        return IntentResult("local",
            _ack(persona, f"It's {now}.", f"It's {now}, darling~."), intent="time")
    if re.search(r"\bwhat('s| is) (the |today's )?date\b|\bwhat day is (it|today)\b", text):
        from datetime import datetime
        today = datetime.now().strftime("%A, %B %d")
        return IntentResult("local",
            _ack(persona, f"Today is {today}.", f"It's {today}, darling~."), intent="date")
    return None


# ── General tools (self-contained tool engine) ───────────

def _intent_tools(text: str, persona: str) -> "IntentResult | None":
    """Route to the local tool engine (time/files/system/web/math/notes/...).

    Runs BEFORE agent delegation so broad agent triggers ("check the",
    "find out") don't hijack precise tool queries. Returns None when no tool
    matches → falls through to agent/LLM.
    """
    try:
        from tool_engine import run_tool
        reply = run_tool(text)
    except Exception as e:
        logger.warning(f"[INTENT] tool engine error: {e}")
        return None
    if not reply:
        return None
    return IntentResult("local", reply, intent="tool")


# ── Agent/session status (Hermes + Pi + Prime bridge) ────

_AGENTS_STATUS_TRIGGERS = re.compile(
    r"\bwhat('s| is) (everyone|everybody|hermes|pi|prime|the agents?|all the agents?) (doing|up to)\b|"
    r"\bwhat('s| is) going on\b|\bagent status\b|\bagents? status\b|"
    r"\bshow (me )?(the )?(running )?sessions?\b|\bwhat sessions\b|\bany live sessions\b|"
    r"\bwho('s| is) working\b|\bwhat('s| is) (currently |right )?running\b|"
    r"\bcurrent(ly)? running\b|\brunning sessions\b|\bwhat are (you|they) working on\b|"
    r"\bwhich agent(s)? (is|are) running\b|\bwhich agent\b|\bwhat agent(s)? (is|are) running\b|"
    r"\bwho('s| is) running\b|\bwhich (bot|assistant|ai) is running\b|"
    r"\bwhat('s| is) running\b|\btell me what('s| is) running\b",
    re.IGNORECASE,
)


def _intent_agents_status(text: str, persona: str) -> "IntentResult | None":
    """What are Hermes/Pi/Prime doing right now — live sessions + services."""
    if not _AGENTS_STATUS_TRIGGERS.search(text):
        return None
    try:
        from agent_bridge import overview_speakable
        summary = overview_speakable()
    except Exception as e:
        logger.warning(f"[INTENT] agent bridge error: {e}")
        return None
    if not summary:
        return None
    return IntentResult("local", summary, intent="agents_status")


# ── Agent delegation (complex tasks + general-task fallback) ──
#
# Precise tools run first (_intent_tools). Anything that still looks like an
# ACTIONABLE TASK — and isn't a question — is handed to tool_engine.tool_agent,
# which picks the best agent (Hermes/Pi/Prime), runs it in the background over
# the omni router, saves artifacts to ~/Projects/agent-output/, and speaks up
# when it's done. Pure questions / small talk return None → LLM.

# Explicit "ask <agent>" / "hand this to" requests.
_AGENT_EXPLICIT = re.compile(
    r"\b(ask|use|tell)\s+(hermes|pi|prime)\b|\bhand this to\b|\bdelegate\b|"
    r"\bgive this to (hermes|pi|prime)\b",
    re.IGNORECASE,
)

# Actionable task verbs. Anchored near the start (with optional polite prefix)
# so conversational sentences that merely *contain* a verb don't get hijacked.
_TASK_VERB = re.compile(
    r"^(?:please\s+|kindly\s+|hey\s+|hi\s+|just\s+|go\s+|and\s+|now\s+|ooh\s+)*"
    r"(?:can\s+you\s+|could\s+you\s+|would\s+you\s+|will\s+you\s+|please\s+|"
    r"you\s+need\s+to\s+|i\s+need\s+you\s+to\s+|i\s+want\s+you\s+to\s+|"
    r"i\s+want\s+to\s+|help\s+me\s+|let'?s\s+)?"
    r"(make|create|build|write|code|develop|implement|generate|design|draw|paint|"
    r"fix|debug|repair|install|setup|set\s+up|configure|download|convert|transform|"
    r"research|analyze|analyse|summarize|summarise|compare|review|refactor|"
    r"optimize|optimise|improve|deploy|run|execute|automate|scrape|translate|"
    r"compose|draft|plan|fetch|add|remove|update|change|modify|edit|resize|crop|"
    r"compress|zip|unzip|encrypt|decrypt|backup|restore|migrate|integrate|connect|"
    r"merge|split|combine|sort|filter|format|test|verify|find|get|search\s+for|"
    r"look\s+up|look\s+for|locate|render|export|compile|package|bundle|publish)\b",
    re.IGNORECASE,
)


def _intent_agent(text: str, persona: str) -> "IntentResult | None":
    """Delegate complex / general tasks to the best agent (Hermes/Pi/Prime).

    This is the catch-all: it fires for explicit "ask pi to ..." requests and
    for any task-verb request that the precise tools didn't handle. Returns
    None for questions / small talk so those still go to the LLM.
    """
    t = text.strip()
    low = t.lower()
    if not _AGENT_EXPLICIT.search(low) and not _TASK_VERB.match(low):
        return None
    try:
        from tool_engine import tool_agent
        reply = tool_agent(t)
    except Exception as e:
        logger.warning(f"[INTENT] agent delegation failed: {e}")
        return None
    if not reply:
        return None
    logger.info(f"[INTENT] agent fallback -> {reply[:60]!r}")
    return IntentResult("agent", reply, intent="agent_task")


# ── Router ───────────────────────────────────────────────

def _intent_mood(text: str, persona: str) -> "IntentResult | None":
    """Mood-switch commands: 'be angry', 'romantic mode', 'act funny', 'calm down'."""
    try:
        from persona_moods import detect_mood_command, set_mood, mood_ack, tick_mood
    except Exception:
        return None
    mood = detect_mood_command(text)
    if not mood:
        return None
    set_mood(persona, mood)
    tick_mood(persona)  # the command turn itself counts
    return IntentResult("local", mood_ack(persona, mood), intent="mood")


def _intent_worker_say(text: str, persona: str) -> "IntentResult | None":
    """Direct worker dispatch: 'have/tell/let/make <worker> say/read/announce <text>'.

    Synthesizes the text in the worker's Pocket voice via the :9881 persona
    adapter (CPU), plays it locally, and returns a short persona-voice ack.
    Falls through (None) for unknown worker names.
    """
    m = re.match(r"^\s*(?:have|tell|let|make)\s+([a-zA-Z_0-9]+)\s+(?:say|read|announce|speak)\s+(.+)$",
                 text, re.I)
    if not m:
        return None
    name = m.group(1).lower()
    from persona import load_workers
    if name not in load_workers():
        return None
    spoken = m.group(2).strip().strip('"')
    try:
        import json as _json
        import urllib.request as _url
        req = _url.Request("http://127.0.0.1:9881/synthesize",
                           data=_json.dumps({"voice": name, "text": spoken}).encode(),
                           headers={"Content-Type": "application/json"})
        d = _json.loads(_url.urlopen(req, timeout=120).read())
        wav = bytes.fromhex(d["wav_hex"])
        import subprocess as _sp
        p = _sp.Popen(["aplay", "-q", "-"], stdin=_sp.PIPE)
        p.communicate(input=wav, timeout=120)
    except Exception as e:
        logger.warning(f"[INTENT] worker_say '{name}' failed: {e}")
        return IntentResult("local", reply=f"That voice is unavailable right now.", intent="worker_say")
    return IntentResult("local", reply="", intent="worker_say", detail=name)


def route_intent(transcript: str, persona: str) -> "IntentResult | None":
    """Route a transcript to a local action, an agent, or None (→ LLM).

    Order matters: mood commands first (never delegate 'be funny' to an agent),
    then playback/open/volume/time precise patterns, then broader agent delegation.
    """
    if not transcript:
        return None
    text = transcript.strip().lower()
    # Strip leading wake word
    for wake in ("moonlight", "zero two", "hey mi"):
        if text.startswith(wake):
            text = text[len(wake):].strip(" ,.!")
            break
    if not text:
        return None

    from realtime_voice import get_mode
    local_only = get_mode() == "local"
    handlers = (_intent_mood, _intent_playback, _intent_open, _intent_volume, _intent_time)
    if local_only:
        handlers=(_intent_mood,)
        if re.match(r"^(?:please\s+)?(?:open|play|pause|resume|skip|stop|volume|turn|set)\b",text):
            handlers=(*handlers,_intent_playback,_intent_open,_intent_volume)
    else:
        handlers = (_intent_worker_say, *handlers, _intent_agents_status, _intent_tools)
    for handler in handlers:
        try:
            res = handler(text, persona)
            if res:
                logger.info(f"[INTENT] {res.intent} -> local: {res.reply!r}")
                return res
        except Exception as e:
            logger.warning(f"[INTENT] handler error: {e}")

    if local_only:
        return None

    # Agent delegation for complex tasks
    try:
        res = _intent_agent(text, persona)
        if res:
            logger.info(f"[INTENT] agent task -> {res.detail}")
            return res
    except Exception as e:
        logger.warning(f"[INTENT] agent error: {e}")

    return None
