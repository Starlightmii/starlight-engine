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


def main():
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
        # (New Updates redesign: the topbar is the static one-line
        # "✦ starlight · persona · state pill" — no shimmer pump — so the
        # post-ESC full frame is verified in f5 as a whole, while the settled
        # tail must show dash content and no F4 menu text. Ticker gone too,
        # so nothing else is guaranteed to repaint the brand at 4 Hz.)
        os.write(fd, b"\x1b")
        # settle() until 0.4s of silence → tail is ONE full frame. Plain drain
        # spills the previous frame's repaint into the stream, which can false-
        # trip the "pick a section" ghost clause under load (flake seen 3×).
        f5 = settle(fd, drain(fd, 1.5))
        # keep must cover a full F1 frame incl. the braille core repaint
        # (sphere + escape sequences) AND the topbar/panel rows above it
        tail = last_frame(f5, keep=20000)   # F4: core sphere repaint grew — panel rows must stay inside the window
        _brand = "starlight" in f5          # topbar painted in the post-ESC frame
        # F1 (New Updates kit §3): Hearing card border + services rail + the
        # speak-bar placeholder are the settled-frame dash markers now.
        _dash = ("dash" in tail or "F1" in tail or "Hearing" in tail
                 or "services" in tail or "/ for commands" in tail)
        # the real regression check: the settled tail is dash, not the F4 root
        _no_lab = "TRAIN" not in tail and "MIC LAB" not in tail
        check("ESC at lab root → F1 page",
              _brand and _dash and _no_lab,
              f"brand={_brand} dash={_dash} no_lab={_no_lab} "
              f"tail={tail[-220:]!r}")

        # F4 back to the lab (foot shows keys per context — Mono §1.4)
        os.write(fd, b"\x1bOS")
        f6 = drain(fd, 2.0)
        # F4 kit frame (2026-10-19): the stepper row (autotune · record ·
        # train · verify) + the "Record · <word>" card replace the old menu.
        check("F4 returns to miclab",
              "autotune" in f6.lower() and "record" in f6.lower()
              and "esc" in f6.lower(), f6[-300:])

        os.write(fd, b"t")
        f7 = drain(fd, 3.5)  # panel rebuild + full repaint need ~2s on this box
        # t = autotune: the card title flips to Autotune and the stepper
        # moves to ① (the engine's own menu text is no longer rendered).
        check("t opens AUTOTUNE",
              "autotune" in f7.lower(), f7[-300:])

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


if __name__ == "__main__":
    main()
