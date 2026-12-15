"""Visible web playback for the existing Full owner browser tool.

Match a browser's MPRIS metadata to the requested public URL. A launcher exit
status, a page title, and even a static Playing state cannot prove progress.
No site-specific lookup, fallback player or search is performed here.
"""
from __future__ import annotations

import re
import shutil
import time
from urllib.parse import urlsplit

from . import native
from .browser import normalize_url


_PLAYERS = re.compile(r"(firefox|chromium|chrome|google-chrome)(?:[.\-][A-Za-z0-9_.-]+)?", re.I)
_FORMAT = "{{status}}\t{{position}}\t{{xesam:url}}"


def _identity(url):
    if (not isinstance(url,str) or not url.lower().startswith(("http://","https://"))
            or "\\" in url or "@" in urlsplit(url).netloc):
        raise ValueError("Expected a direct page URL.")
    parsed = urlsplit(normalize_url(url))
    return (parsed.scheme, parsed.hostname, parsed.port, parsed.path,
            parsed.query,
            parsed.fragment)


def _sample(player, target, run):
    raw = run(["--player", player, "metadata", "--format", _FORMAT])
    try:
        status, position, url = raw.split("\t", 2)
        if status in ("Paused", "Playing") and _identity(url) == target:
            return status, int(position) if position.isdecimal() else None
    except (TypeError, ValueError):
        pass
    return None


def play(value, browser, *, cancelled, timeout=7.0, already_opened=False):
    """Open once, or resume a matching session, and verify advancing position."""
    from . import access
    try:
        target = _identity(value)
    except ValueError:
        return {"error": "Playback needs a direct public HTTP(S) page URL.",
                "status": "error", "stage": "preflight", "execution_started": False}
    deadline = time.monotonic() + timeout
    playerctl = shutil.which("playerctl", path="/usr/bin:/bin")

    def active():
        return time.monotonic() < deadline and not cancelled() and access.mode() == "system"

    def run(args):
        if not playerctl or not active():
            return ""
        left = deadline - time.monotonic()
        return native._run([playerctl, *args], timeout=max(.05, min(.7, left))).get("output", "")

    def match():
        for name in run(["--list-all"]).splitlines()[:12]:
            player = _PLAYERS.fullmatch(name)
            if not player or not active():
                continue
            family = player[1].lower()
            if browser != "default" and browser != family and not (
                    browser == "chrome" and family in ("google-chrome", "chromium")):
                continue
            sample = _sample(name, target, run)
            if sample:
                return name, sample
        return None, None

    info = {"website": target[1], "browser": browser, "launched": False, "action":"play",
            "playback_verified": False, "verified": False}
    player, sample = match()
    if not player and not already_opened:
        if not active():
            return {**info, "error": "Playback stopped before opening a page.",
                    "execution_started": False}
        opened = native.open_web("open", value, browser)
        if "error" in opened:
            return {**info,**opened}
        info.update(opened)
    requested = False
    previous = None
    while playerctl and active():
        if not player:
            player, sample = match()
        if sample:
            state, position = sample
            info["player_state"] = state
            if state == "Paused" and not requested and previous is None:
                # Never toggle or resume a different player after losing a match.
                requested = True
                confirmed = _sample(player,target,run)
                if not confirmed or confirmed[0]!="Paused":
                    sample=confirmed
                    continue
                info["execution_started"] = True
                run(["--player", player, "play"])
            if state == "Playing" and position is not None:
                if previous is not None and position - previous >= 250_000 and active():
                    return {**info, "status": "playing", "verified": True,
                            "playback_verified": True,
                            "message": f"Playback is advancing on {target[1]}."}
                if previous is None or position < previous:
                    previous = position
            else:
                previous = None
        elif player:
            break
        time.sleep(.15)
        if player:
            sample = _sample(player, target, run)
    return {**info, "status": "playback_unconfirmed", "retry_original": False, "cancelled":bool(cancelled()),
            "message": f"I couldn't confirm playback on {target[1]}. Check the browser tab."}
