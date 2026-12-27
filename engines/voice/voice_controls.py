"""Owner-only self controls shared by voice, the assistant tool and the UI."""
from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar

from desktop import os_control
import persona
import power_modes
import wake_lock

AUDIBLE = ContextVar("starlight_control_audible", default=True)
ACTIONS = {
    "power_mode": {"mode"},
    "toggle_engine": {"component", "enabled"},
    "wake_lock": {"phrase"},
    "unlock": set(),
    "set_persona": {"persona"},
}
_PREFIX = re.compile(r"^(?:(?:hey|please|can you|could you|would you|starlight|jarvis|moonlight|zero two)[ ,]+)+", re.I)
_LOCK = re.compile(
    r"(?:don['’]?t (?:move (?:or|and) )?(?:say anything|speak|talk|move|do anything)"
    r"|do not (?:move (?:or|and) )?(?:say anything|speak|talk|move|do anything)"
    r"|(?:stay|be|remain) (?:silent|quiet|locked)|lock (?:yourself|down)|(?:wake[ -]?)?lock)"
    r"[ ,]+until (?:i|you) (?:say|hear)[ ,:]+(.+)", re.I)
_COMPONENT = r"(stt|s t t|asr|speech to text|speech recognition|tts|t t s|text to speech|llm|l l m|language model)"
_TAIL = r"(?: (?:engine|service|model))?(?: to (?:save|free|reclaim) (?:vram|memory|power))?"
_PERSONAS = r"(jarvis|moonlight|zero two|zero 2|mi|cat|default)"


@contextmanager
def audio(enabled):
    token = AUDIBLE.set(enabled)
    try:
        yield
    finally:
        AUDIBLE.reset(token)


def parse(text):
    """Full utterances only. A quoted example or general question has no effect."""
    if not isinstance(text, str) or len(text) > 768:
        return None
    raw = " ".join(text.split()).strip(" .!?")
    q = _PREFIX.sub("", raw)
    if q.lower() in ("mode", "mode on"):
        q = re.sub(r"^(?:please|hey)[ ,]+", "", raw, flags=re.I)
    lock = _LOCK.fullmatch(q)
    if lock:
        return {"action": "wake_lock", "phrase": lock[1].strip(' "\'“”‘’')}
    q = re.sub(r"\s+", " ", q.lower().replace("-", " ").replace("_", " ").replace(".", ""))
    q = re.sub(r"[, ]+(?:please|now|for now)$", "", q)
    if q in ("power status", "power mode status", "check power mode", "what power mode are you in",
             "what is your power mode", "show power status"):
        return {"action": "power_mode", "mode": "status"}
    m = re.fullmatch(r"(?:(?:go to|go into|enter|switch to|use|enable|turn on|activate|set(?: power mode to)?) )?"
                     r"(power sav(?:e|ing)|balanced|stt off|boost)(?: mode)?", q)
    if m:
        return {"action": "power_mode", "mode": {"power saving": "power_save", "power save": "power_save",
                                                "stt off": "balanced"}.get(m[1], m[1])}
    m = re.fullmatch(r"(?:(?:turn|switch) (on|off)|(enable|disable|start|stop)) (?:your |the )?"
                     + _COMPONENT + _TAIL, q)
    if m:
        enabled, key = (m[1] or m[2]) in ("on", "enable", "start"), m[3]
    else:
        m = re.fullmatch(r"(?:turn|switch) (?:your |the )?" + _COMPONENT +
                         r"(?: (?:engine|service|model))? (?:back )?(on|off)"
                         r"(?: to (?:save|free|reclaim) (?:vram|memory|power))?", q)
        if m:
            enabled, key = m[2] == "on", m[1]
    if m:
        key = key.replace(" ", "")
        key = {"asr": "stt", "speechtotext": "stt", "speechrecognition": "stt",
               "texttospeech": "tts", "languagemodel": "llm"}.get(key, key)
        return {"action": "toggle_engine", "component": key, "enabled": enabled}
    if q in ("turn off cat mode", "stop acting like a cat", "exit cat mode", "cat mode off", "disable cat mode"):
        return {"action": "set_persona", "persona": "cat_off"}
    if q in ("reset persona", "restore default persona", "exit jarvis mode", "turn off jarvis mode"):
        return {"action": "set_persona", "persona": "default"}
    m = re.fullmatch(r"(?:(?:switch to|use|activate|enable|turn on|act like|become|set persona to) (?:a )?"
                     + _PERSONAS + r"(?: (?:mode|persona))?|" + _PERSONAS + r" mode(?: on)?)", q)
    if m:
        key = (m[1] or m[2]).replace("zero 2", "zero_two").replace(" ", "_")
        return {"action": "set_persona", "persona": key}
    return None


def private_audio(text):
    return bool(text and (parse(text) or {}).get("action") == "wake_lock")


def public_audio_stats(semantic, live, *, private=False):
    """Keep fallback dictation and the lock command out of the HUD/F8 feed."""
    fields = ("last_partial", "last_committed", "last_provisional", "last_final")
    if (private or wake_lock.locked() or private_audio(semantic.get("transcript"))
            or any(private_audio(live.get(k)) for k in fields)):
        semantic = dict(semantic, transcript="")
        live = {k: "" if k in fields else v for k, v in live.items()}
    return semantic, live


def validate(args):
    action = args.get("action")
    if not isinstance(action, str) or action not in ACTIONS or set(args) != {"action"} | ACTIONS[action]:
        raise ValueError("Provide only the fields required for this assistant action.")
    if action == "wake_lock":
        wake_lock.validate_phrase(args["phrase"])
    if action == "toggle_engine" and (type(args["enabled"]) is not bool
                                      or not isinstance(args["component"], str)
                                      or args["component"] not in power_modes.UNITS):
        raise ValueError("Choose stt, tts or llm and a boolean enabled value.")
    if action == "power_mode" and args["mode"] not in (*power_modes.MODES, "stt_off", "status"):
        raise ValueError("Unknown power mode.")
    if action == "set_persona" and args["persona"] not in (*persona.PRESETS, "default", "cat_off"):
        raise ValueError("Unknown persona.")


def canvas_state():
    """A small, non-secret Canvas summary for the live status feeds."""
    try:
        from canvas.server import get_canvas
        snap = get_canvas().snapshot()
    except Exception:
        return {"mode": None, "dock": None, "visible": False,
                "window_connected": False, "has_document": False,
                "title": None}
    current = snap.get("current") if isinstance(snap.get("current"), dict) else None
    title = current.get("title") if current else None
    return {
        "mode": snap.get("mode"),
        "dock": snap.get("dock"),
        "visible": bool(snap.get("visible")),
        "window_connected": bool(snap.get("window_connected")),
        "has_document": bool(current),
        "title": str(title)[:200] if isinstance(title, str) else None,
        "revision": snap.get("revision"),
        "documents": snap.get("documents", 0),
    }


def autopilot_state():
    """Read-only Autopilot settings/status; never raises into a status route."""
    try:
        from brain import autopilot
        return autopilot.status()
    except Exception:
        return {"enabled": False, "error": "Autopilot unavailable."}


def status():
    power = power_modes.status()
    return {**power, "power_mode": power.get("mode"),
            "wake_lock": wake_lock.controller().status(),
            "persona": persona.session_preset() or "default",
            "canvas": canvas_state(),
            "autopilot": autopilot_state()}


def _summary(result):
    if not result.get("ok"):
        return "Power change incomplete. " + ". ".join(result.get("errors", ["Check power status."]))
    label = {"power_save": "Power Save", "balanced": "Balanced", "boost": "Boost",
             "custom": "Custom"}[result["mode"]]
    off = [k.upper() for k, v in result["components"].items() if not v["enabled"]]
    line = f"{label} mode." + (" " + ", ".join(off) + " off." if off else " All engines ready.")
    freed = result.get("freed_mib")
    if freed is not None and freed > 0:
        line += f" GPU usage fell by {freed} MiB."
    return line


def perform(args, *, audible=True):
    validate(args)
    action = args["action"]
    gate = wake_lock.controller()
    if action == "unlock":
        return gate.unlock(confirm=audible)
    if gate.locked:
        return {"ok": False, "locked": True, "message": "Locked. Use the unlock control."}
    if action == "wake_lock":
        return gate.lock(args["phrase"])
    if action == "set_persona":
        name = args["persona"]
        selected = persona.set_preset(name)
        if audible and name in ("cat", "cat_off"):
            os_control.play_sound("cat_meow" if name == "cat" else "cat_purr")
        label = "J.A.R.V.I.S." if selected == "jarvis" else (selected or "default").replace("_", " ").title()
        return {"ok": True, "persona": selected or "default", "message": f"{label} mode active for this session."}
    if action == "toggle_engine":
        result = power_modes.set_component(args["component"], args["enabled"])
    elif args["mode"] == "status":
        result = power_modes.status()
    else:
        result = power_modes.set_mode(args["mode"])
    result = dict(result, message=_summary(result), wake_lock=gate.status())
    if gate.error:
        result["message"] += " " + gate.error
    if audible and result["ok"] and args.get("mode") != "status" and not power_modes.enabled("tts"):
        os_control.play_sound("sleep")
    return result


def http(path, body):
    if not isinstance(body, dict):
        raise ValueError("Expected a JSON object.")
    body = body.copy()
    audible = body.pop("audible", True)
    if type(audible) is not bool:
        raise ValueError("audible must be boolean")
    if path == "/power/unlock":
        if not set(body) <= {"restore"}:
            raise ValueError("Only restore and audible are supported.")
        return wake_lock.controller().unlock(restore=body.get("restore", True), confirm=audible)
    if path == "/power/lock" and set(body) == {"phrase"}:
        return perform(dict(action="wake_lock", **body))
    if path == "/power/mode":
        if set(body) == {"mode"}:
            return perform(dict(action="power_mode", **body), audible=audible)
        if set(body) == {"component", "enabled"}:
            return perform(dict(action="toggle_engine", **body), audible=audible)
    raise ValueError("Invalid power control request.")


def text_reply(text, base_persona, *, owner=True):
    """When local inference is suspended, respect the owner's cloud preference.

    Freeze the configured local OmniRoute gateway, use no tools/history and
    fail closed. A power change never edits provider settings.
    """
    from urllib.parse import urlsplit
    from brain import provider, self_control
    from realtime_voice import get_mode
    notice = "Local model off. Select Boost to resume local replies."
    if not owner or wake_lock.locked() or get_mode() not in ("omni", "both"):
        return notice, None
    epoch = self_control.epoch()
    try:
        route = provider.configured("omni")
        url = urlsplit(route.base)
        if (url.hostname not in ("127.0.0.1", "localhost", "::1") or url.port != 20128
                or url.scheme not in ("http", "https")):
            return notice, None
        style = persona.spoken_style(base_persona) or "You are a concise voice assistant."
        messages = [{"role": "system", "content": "# Persona\n" + style +
                     "\n# Tool Calling Rules\nAnswer in text only. Local engines are paused. "
                     "You have no tools. Never claim to take actions."},
                    {"role": "user", "content": text[:4000]}]
        with provider.interruptible(lambda: self_control.interrupted(epoch)):
            if self_control.interrupted(epoch):
                return "", None
            choice = route.request(messages, [], reasoning=False, max_tokens=360, timeout=15)
        value = (choice["message"].get("content") or "").strip()
        if self_control.interrupted(epoch):
            return "", None
        if choice["finish_reason"] == "stop" and value:
            return value, route.model
    except (provider.ProviderError, KeyError, ValueError, OSError, RuntimeError):
        pass
    return "OmniRoute unavailable. Select Boost for local replies.", None
