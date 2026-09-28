"""Pty-level verification of the tui4 F4 Mic Lab page (P4 gate).

Boots the real tui4 app on a pty with --page miclab, writes keys, drains
frames, asserts what's rendered. Ports the v1 repro (miclab_pty_test.py):
i, i, ESC must land back on the TRAIN menu, not F1.
"""
import os
import pty
import re
import select
import sys
import time

VENV = "/opt/starlight-venvs/moonlight-v2/bin/python3"
REPO = os.path.expanduser("~/Projects/starlight")

fails = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name +
          (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


def drain(fd, secs):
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


def settle(fd, base, extra=2.0):
    """Append stream until 0.4s of silence so the tail is one full frame."""
    q_end = time.time() + extra
    quiet = b""
    while time.time() < q_end:
        rr, _, _ = select.select([fd], [], [], 0.4)
        if not rr:
            continue
        try:
            quiet += os.read(fd, 65536)
        except OSError:
            break
    return base + quiet.decode("utf-8", "ignore")


def last_frame(stream, keep=3500):
    """Strip ANSI, return the tail = newest settled frame."""
    return re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", stream)[-keep:]


pid, fd = pty.fork()
if pid == 0:                                    # child: the real tui4 app
    os.environ["TERM"] = "xterm-256color"
    os.environ["COLUMNS"] = "120"
    os.environ["LINES"] = "40"
    os.chdir(REPO)
    os.execv(VENV, [VENV, "-u", "-m", "engines.voice.tui4",
                    "--no-login", "--page", "miclab"])

try:
    boot = drain(fd, 5.0)
    check("tui4 boots to miclab page",
          "MIC LAB" in boot and "record" in boot, "no miclab in boot frame")

    os.write(fd, b"i")
    f1 = drain(fd, 2.0)   # F4: 5 Static repaints per 0.3s tick — needs >1.2s
    check("i opens TRAIN", "TRAIN" in f1 and "IMPORT" in f1)

    os.write(fd, b"i")
    f2 = drain(fd, 2.0)
    check("i opens path input", "path" in f2.lower() and "esc" in f2.lower())

    # THE BUG: ESC must return to TRAIN, not jump to F1
    os.write(fd, b"\x1b")
    f3 = drain(fd, 2.0)
    check("ESC from input → TRAIN (the reported bug)",
          "TRAIN" in f3 and "IMPORT" in f3, f3[-400:])

    os.write(fd, b"\x1b")
    f4 = drain(fd, 2.0)
    # F4 root copy: teacher stepper ("teach her to wake…"), v1's
    # "pick a section" line was replaced in the F4 redesign
    check("ESC from TRAIN → lab root",
          "teach her to wake" in f4 and "MIC LAB" in f4, f4[-300:])

    # ESC at root → F1 dashboard. Assert on the settled last frame (ghosts).
    # (topbar wordmark is the spaced Astra gradient "S T A R L I G H T" since
    # the GPT-6 Astra-day pass — was "🌙 STARLIGHT", before that "…VOICE".
    # Ticker messages rotate per second, so assert on the stable tab rail,
    # not on any one hint string.)
    os.write(fd, b"\x1b")
    # settle() until 0.4s of silence → tail is ONE full frame. Plain drain
    # spills the previous frame's repaint into the stream, which can false-
    # trip the "pick a section" ghost clause under load (flake seen 3×).
    f5 = settle(fd, drain(fd, 1.5))
    # keep must cover a full F1 frame incl. the braille core repaint
    # (sphere + escape sequences) AND the topbar/panel rows above it
    tail = last_frame(f5, keep=20000)   # F4: core sphere repaint grew — panel rows must stay inside the window
    _moon = "🌙" in tail
    _dash = ("dash" in tail or "F1" in tail
             or "BIOMETRIC" in tail)  # F1 right-column panel (AGI §3)
    # judge ghost on the FINAL frame only: the shimmer wordmark is
    # repainted every tick, so content after the LAST wordmark is the
    # newest frame slice — pre-ESC spill lives before it.
    _segs = tail.split("S T A R L I G H T")
    _final = _segs[-1] if len(_segs) > 1 else tail
    _ghost = "pick a section" in _final
    check("ESC at lab root → F1 page",
          _moon and _dash and not _ghost,
          f"moon={_moon} dash={_dash} ghost={_ghost} "
          f"tail={tail[-220:]!r}")

    # F4 back to the lab (foot shows keys per context — Mono §1.4)
    os.write(fd, b"\x1bOS")
    f6 = drain(fd, 2.0)
    check("F4 returns to miclab",
          "MIC LAB" in f6 and "esc" in f6.lower())

    os.write(fd, b"t")
    f7 = drain(fd, 3.5)  # panel rebuild + full repaint need ~2s on this box
    check("t opens AUTOTUNE with hints",
          "AUTOTUNE" in f7 and "START" in f7, f7[-300:])

    os.write(fd, b"\x1b")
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
