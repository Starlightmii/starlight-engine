#!/usr/bin/env python3
"""Pty-level verification of the F4 Mic Lab page (plan P6).

Boots the real voice_tui dashboard on a pty with --page miclab, writes
keys, drains frames, asserts what's rendered. The exact user repro —
i, i, ESC — must land back on the TRAIN menu, not F1.
"""
import os, pty, re, select, subprocess, sys, time

VENV = "/opt/starlight-venvs/moonlight-v2/bin/python3"
REPO = os.path.expanduser("~/Projects/starlight")

fails = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


def drain(fd, secs):
    """Read everything available for ~secs, return decoded text."""
    out = b""
    end = time.time() + secs
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.05)
        if r:
            try:
                out += os.read(fd, 65536)
            except OSError:
                break
    return out.decode("utf-8", "ignore")


pid, fd = pty.fork()
if pid == 0:                                    # child: the real dashboard
    os.environ["TERM"] = "xterm-256color"
    os.environ["COLUMNS"] = "120"
    os.environ["LINES"] = "40"
    os.chdir(REPO)
    os.execv(VENV, [VENV, "-u", "-m", "engines.voice.voice_tui",
                    "--page", "miclab"])

try:
    # boot frame
    boot = drain(fd, 4.0)
    check("dashboard boots to miclab page",
          "MIC LAB" in boot and "record" in boot, "no miclab in boot frame")

    # i → TRAIN menu
    os.write(fd, b"i")
    f1 = drain(fd, 1.2)
    check("i opens TRAIN", "TRAIN" in f1 and "IMPORT" in f1)

    # i → path input
    os.write(fd, b"i")
    f2 = drain(fd, 1.2)
    check("i opens path input", ("path" in f2.lower() and "esc" in f2.lower()))

    # THE BUG: ESC must return to TRAIN, not jump to F1
    os.write(fd, b"\x1b")
    f3 = drain(fd, 1.2)
    check("ESC from input → TRAIN (the reported bug)",
          "TRAIN" in f3 and "IMPORT" in f3, f3[-400:])

    # ESC again → lab root
    os.write(fd, b"\x1b")
    f4 = drain(fd, 1.2)
    check("ESC from TRAIN → lab root",
          "pick a section" in f4 or "AUTOTUNE" in f4, f4[-300:])

    # ESC at root → leaves to F1 main page. NOTE: Rich screen-diff repaints
    # can leave stale glyph fragments of the previous frame in the byte
    # stream, so a naive "MIC LAB not in stream" lies. Assert on the LAST
    # rendered screen instead: trigger one more repaint, split frames on
    # cursor-home, and check the newest one.
    os.write(fd, b"\x1b")
    f5 = drain(fd, 2.0)
    # settle: read until 0.4s of silence, so the stream tail is one full
    # settled frame (mid-repaint tails mislead)
    quiet = b""
    q_end = time.time() + 2.0
    while time.time() < q_end:
        rr, _, _ = select.select([fd], [], [], 0.4)
        if not rr:
            continue
        try:
            quiet += os.read(fd, 65536)
        except OSError:
            break
    f5 += quiet.decode("utf-8", "ignore")
    # last full repaint = the tail of the stream (older frames leave ghosts)
    tail = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", f5)[-3500:]
    check("ESC at lab root → F1 page",
          "GPU" in tail and "PIPELINE" in tail
          and "pick a section" not in tail,
          f5[-300:])

    # back into the lab for the footer hint check (F4 = ESC O S)
    os.write(fd, b"\x1bOS")
    f6 = drain(fd, 2.0)
    check("F4 returns to miclab", "MIC LAB" in f6 and "esc F1" in f6)

    os.write(fd, b"t")       # autotune menu → context hints change
    f7 = drain(fd, 1.5)
    check("t opens AUTOTUNE with hints",
          "AUTOTUNE" in f7 and "START" in f7, f7[-300:])

    os.write(fd, b"\x1b")    # back out to lab root
    drain(fd, 1.0)
finally:
    try:
        os.kill(pid, 9)
        os.waitpid(pid, 0)
    except ChildProcessError:
        pass

print()
if fails:
    print(f"{len(fails)} FAILED: " + ", ".join(fails))
    sys.exit(1)
print("ALL PASSES")
