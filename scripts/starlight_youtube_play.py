#!/usr/bin/env python3
"""Open one random YouTube track in a fresh desktop Chromium/Chrome window."""
from __future__ import annotations

import argparse
import os
import random
import re
import shutil
import sys
import time
from urllib.parse import parse_qs, urlsplit

TRACKS = ("FxzBvqY5PP0", "YF1R0hc5Q2I", "djV11Xbc914")
PROBE = """() => {
    const video = document.querySelector('video.html5-main-video');
    if (!video) return null;
    return {time: video.currentTime, paused: video.paused, ended: video.ended,
            muted: video.muted || video.volume === 0, duration: Number.isFinite(video.duration) ? video.duration : 0,
            ready: video.readyState, ad: !!document.querySelector('.ad-showing')};
}"""


def is_track(url, video_id):
    parts = urlsplit(url)
    return (parts.scheme == "https" and parts.hostname == "www.youtube.com"
            and parts.path == "/watch" and parse_qs(parts.query).get("v") == [video_id])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="print the watch URL; no desktop or network access")
    parser.add_argument("--check-silent", action="store_true", help="check muted playback without keeping the player open")
    parser.add_argument("--video-id", help="play this specific public YouTube video ID")
    parser.add_argument("--background", action="store_true", help="play through a headless background Chromium process")
    args = parser.parse_args()
    if args.video_id and not re.fullmatch(r"[A-Za-z0-9_-]{11}", args.video_id):
        parser.error("expected an 11-character YouTube video ID")
    vid = args.video_id or random.choice(TRACKS)
    url = "https://www.youtube.com/watch?v=" + vid
    if args.dry_run:
        print(url)
        return 0
    try:
        from playwright.sync_api import sync_playwright, Error, TimeoutError
    except ImportError:
        print("Run with Starlight's Python environment (Playwright is required).", file=sys.stderr)
        return 2
    browser = next((p for n in ("google-chrome-stable", "google-chrome", "chromium")
                    if (p := shutil.which(n))), None)
    if not browser:
        print("No Google Chrome or Chromium found.", file=sys.stderr)
        return 2
    if not (args.check_silent or args.background) and not (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")):
        print("No graphical desktop detected.", file=sys.stderr)
        return 2
    launch_flags = ["--no-first-run", "--disable-sync"]
    if args.check_silent:
        launch_flags.append("--mute-audio")
    try:
        with sync_playwright() as pw:
            app = pw.chromium.launch(executable_path=browser, headless=args.check_silent or args.background,
                                     chromium_sandbox=True, args=launch_flags,
                                     ignore_default_args=["--mute-audio"] if args.background and not args.check_silent else None)
            try:
                context = app.new_context(accept_downloads=False, service_workers="block")
                page = context.new_page()
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=16000)
                except TimeoutError:
                    pass
                clicked, first = False, None
                stop = time.monotonic() + 26
                while time.monotonic() < stop and not page.is_closed():
                    if not is_track(page.url, vid):
                        print("The selected watch page redirected; playback was not verified.", file=sys.stderr)
                        return 1
                    state = page.evaluate(PROBE)
                    if state and state["paused"] and not clicked:
                        button = page.locator("button.ytp-play-button")
                        if button.count() == 1 and button.is_visible():
                            try:
                                button.click(timeout=1100)
                                clicked = True
                            except TimeoutError:
                                pass
                    if state and not state["paused"] and not state["ended"] and not state["ad"] and state["ready"] >= 2:
                        if first is None or state["time"] < first:
                            first = state["time"]
                        if state["time"] - first >= 0.4:
                            if args.background and not args.check_silent and state["muted"]:
                                print("The selected video is muted; audible playback was not verified.", file=sys.stderr)
                                return 1
                            mode = "muted " if state["muted"] or args.check_silent else "background " if args.background else ""
                            print(f"Verified {mode}playback: {url} "
                                  f"({first:.2f}s → {state['time']:.2f}s)", flush=True)
                            if not args.check_silent:
                                deadline = time.monotonic() + min(420, max(15, state["duration"] - state["time"] + 4))
                                while time.monotonic() < deadline and not page.is_closed() and is_track(page.url, vid):
                                    state = page.evaluate(PROBE)
                                    if state and (state["ended"] or state["duration"] and state["time"] >= state["duration"] - 0.3):
                                        break
                                    page.wait_for_timeout(250)
                            return 0
                    else:
                        first = None
                    page.wait_for_timeout(300)
                print("The video opened, but playback was not verified.", file=sys.stderr)
                return 1
            finally:
                app.close()
    except Error as e:
        print("Chromium did not complete playback: " + type(e).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
