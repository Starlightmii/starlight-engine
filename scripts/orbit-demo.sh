#!/usr/bin/env bash
# Starlight Orbit, an offline preview. It never invokes the real installer.
set -euo pipefail
if ! command -v python3 >/dev/null 2>&1; then
    printf '%s\n' 'Orbit preview needs Python 3 (no extra packages).' >&2
    exit 1
fi
exec python3 -B - "${BASH_SOURCE[0]}" "$@" 3<&0 <<'ORBIT_PYTHON'
import argparse
from pathlib import Path
import io
import struct
import subprocess
import wave
import math
import os
import select
import shutil
import signal
import sys
import termios
import textwrap
import time
import tty
import unicodedata

ESC = "\033["
RESET = ESC + "0m"
ALT_ON = ESC + "?1049h" + ESC + "?25l" + ESC + "?7l" + ESC + "?2004h"
ALT_OFF = RESET + ESC + "?2004l" + ESC + "?7h" + ESC + "?25h" + ESC + "?1049l"
TAU = math.tau

# Label, subtitle, simulated frames per second phase duration, and palette.
FLIGHT = ("FLIGHT CHECK", "Checking Linux, Python 3.11, and the chosen install path.", 1.35, 0)
PLANS = {
    "ui": ("TERMINAL UI", "Isolated Python runtime + launcher", "TERMINAL APP READY",
           "bash install.sh --open", (
               FLIGHT,
               ("SOURCE ACQUISITION", "Find the checkout or clone the GitHub repository.", 1.7, 1),
               ("RUNTIME ASSEMBLY", "Create or reuse an isolated Python environment.", 2.45, 2),
               ("LAUNCHER HANDOFF", "Verify the UI and register the per-user launcher.", 1.65, 3))),
    "voice": ("LOCAL VOICE", "Existing ASR, voice, and model files", "LOCAL VOICE PLAN",
              "python3 scripts/install-local.py --help", (
                  FLIGHT,
                  ("ASSET SCAN", "Locate Parakeet, the GGUF brain, and the existing GSV voice bundle.", 1.7, 1),
                  ("RUNTIME LINKS", "Check Python runtimes, model paths, and llama-server.", 2.45, 2),
                  ("SERVICE REVIEW", "Full setup starts user services only after confirmation.", 1.65, 3))),
    "doctor": ("PREFLIGHT", "Read-only paths and setup review", "PREFLIGHT COMPLETE",
               "bash install.sh --check", (
                   FLIGHT,
                   ("SOURCE CHECK", "Check whether a ready checkout is available.", 1.7, 1),
                   ("PLAN REVIEW", "Report readiness without cloning or registering a launcher.", 1.65, 3))),
}
CHOICES = tuple(PLANS)
BOOT_TIME = 1.8
DRILL_AT = .72
PERSONAS = ("moonlight", "zero-two")
SKIN_NAMES = ("MOONLIGHT", "ZERO TWO")
DRILL_REASON = "Fixture Python 3.10; needs 3.11"
DRILL_FIX = "Use a valid Python 3.11 path."
DRILL_HINT = "Real option: --python PATH"
BOOT = ("WAKE THE ORBIT", "ALIGN THE RING ARRAY", "CONSOLE ONLINE")
INSTRUMENTS = (
    ("RADAR SWEEP", "Sweep host & runtime requirements", "Runtime requirements cleared"),
    ("WARP CORRIDOR", "Locate source or existing assets", "Source located"),
    ("RUNTIME FOUNDRY", "Assemble the runtime layers", "Runtime assembled"),
    ("OPTICAL LOCK", "Verify the result before handoff", "Verification complete"),
)
EXTRA_INSTRUMENTS = {
    "APP HANDOFF": ("LAUNCH VIEWPORT", "Frame the onboarding launch", "UI handoff previewed"),
    "SERVICE MAP": ("SIGNAL CONSTELLATION", "Map local voice links", "Service links previewed"),
    "PATH REVIEW": ("ROUTE SPLITTER", "Trace runtime & launcher paths", "Runtime paths previewed"),
    "RECEIPT TRACE": ("RECEIPT COMPOSER", "Assemble the gate trace", "Receipt trace previewed"),
}

MOONLIGHT = (
    ((17, 42, 76), (43, 116, 188), (91, 218, 255), (213, 251, 255), (17, 33, 81, 159)),
    ((37, 29, 83), (91, 68, 176), (185, 132, 255), (232, 216, 255), (17, 62, 141, 189)),
    ((49, 25, 70), (144, 64, 151), (238, 115, 231), (255, 208, 247), (53, 97, 213, 225)),
    ((15, 48, 57), (27, 135, 138), (76, 236, 191), (192, 255, 231), (17, 37, 85, 158)),
)

ZERO_TWO = (
    ((68, 25, 39), (166, 51, 75), (255, 126, 151), (255, 222, 232), (52, 125, 211, 224)),
    ((68, 29, 38), (182, 62, 68), (255, 151, 144), (255, 226, 214), (52, 167, 216, 224)),
    ((57, 26, 57), (163, 55, 108), (255, 134, 189), (255, 229, 243), (53, 126, 212, 225)),
    ((62, 35, 28), (169, 96, 46), (255, 176, 106), (255, 237, 206), (52, 130, 215, 223)),
)
SKINS = (MOONLIGHT, ZERO_TWO)
BLOCKED_COLORS = ((68, 30, 13), (171, 84, 16), (255, 183, 73), (255, 239, 205), (52, 130, 214, 230))


SOUND_RATE = 16000
SOUND_NOTES = {
    "wake": (440, 660), "select": (640,), "review": (520, 780),
    "launch": (392, 588), "phase": (492, 738), "alarm": (349, 277),
    "retry": (466, 698), "done": (523, 659, 784),
}
SOUND_SINKS = (
    ("pw-play", "-",), ("paplay",), ("aplay", "-q", "-"),
)


def chime(cue, persona=0):
    """Short original, softly enveloped mono PCM WAV; lives only in memory."""
    buf = io.BytesIO()
    notes = SOUND_NOTES[cue]
    pitch = .944 if persona else 1
    duration = min(.10, .110 / len(notes))
    count = int(SOUND_RATE * duration)
    edge = int(SOUND_RATE * .010)
    frames = bytearray()
    for hz in notes:
        for index in range(count):
            t = index / SOUND_RATE
            angle = TAU * hz * pitch * t
            envelope = min(1, index / edge, (count-index-1) / edge)
            sample = (math.sin(angle) + .19 * math.sin(2*angle)) * envelope
            frames += struct.pack("<h", int(sample * 2450 * (1 - .6 * index / count)))
    with wave.open(buf, "wb") as out:
        out.setparams((1, 2, SOUND_RATE, 0, "NONE", "not compressed"))
        out.writeframes(frames)
    return buf.getvalue()


class Sound:
    """One bounded child and a one-cue queue; render loop never waits for audio."""

    def __init__(self, enabled=False):
        self.enabled = enabled
        self.sinks = None
        self.failed = False
        self.proc = None
        self.start = 0.0
        self.pending = None
        self.active = None

    def label(self):
        if not self.enabled:return "OFF"
        if self.failed:return "UNAVAILABLE"
        return "ON"

    def stop(self):
        self.pending = None
        self.active = None
        if self.proc is None:return
        if self.proc.poll() is None:self.proc.kill()
        self.proc.wait(timeout=.3)
        self.proc = None

    def toggle(self, persona):
        self.enabled = not self.enabled
        if not self.enabled:
            self.stop()
        else:
            self.failed = False
            self.sinks = None
            self.cue("wake", persona)

    def cue(self, name, persona):
        if self.enabled and not self.failed:
            self.pending = (name, persona)

    def reject_sink(self):
        pending = self.pending or self.active
        self.stop()
        self.sinks.pop(0)
        self.pending = pending

    def tick(self, now):
        if self.proc is not None:
            rc = self.proc.poll()
            if rc is None:
                if now-self.start <= .85:return
                self.reject_sink()
            elif rc:
                self.reject_sink()
            else:
                self.proc = None
                self.active = None
        if self.pending is None:return
        if self.sinks is None:
            self.sinks = [[path, *cmd[1:]] for cmd in SOUND_SINKS
                          if (path := shutil.which(cmd[0]))]
        if not self.sinks:
            self.failed=True
            self.pending=None
            return
        self.active = self.pending
        self.pending = None
        try:
            self.proc = subprocess.Popen(self.sinks[0], stdin=subprocess.PIPE,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.start = now
            # At most 3564 bytes, smaller than one Linux PIPE_BUF (4096).
            with self.proc.stdin as pipe:
                pipe.write(chime(*self.active))
        except OSError:
            self.reject_sink()



CHECKOUT_REQUIRED = ("main.py", "scripts/install-launcher.sh", "bin/starlight",
                     "config/voice-runtime.txt", "engines/voice/tui4/app.py")


def safe_label(value, limit=160):
    return "".join(c for c in str(value) if c.isprintable())[:limit]


def terminal_probe():
    try:
        size = os.get_terminal_size(sys.stdout.fileno())
    except (OSError, ValueError):
        size = None
    tty_label = (f"{size.columns}x{size.lines}" if size and size.columns and size.lines
                 else "not a TTY" if not sys.stdout.isatty() else "size unavailable")
    term = safe_label(os.environ.get("TERM", "dumb"), 45)
    if "NO_COLOR" in os.environ:
        color = "plain (NO_COLOR)"
    elif not sys.stdout.isatty() or term=="dumb":
        color = "plain"
    elif os.environ.get("COLORTERM") in ("truecolor", "24bit"):
        color = "24-bit (advertised)"
    elif "256color" in term:
        color = "256-color (advertised)"
    else:
        color = "ANSI (unverified)"
    return f"Terminal: {tty_label} | {color}"


def inspect_host(source):
    """Process/env facts, PATH searches, and stat calls on known paths only."""
    root = Path(source).resolve().parent.parent
    tools = {name: bool(shutil.which(name)) for name in
             ("git", "curl", "python3.11", "systemctl", "systemd-analyze")}
    audio = [cmd[0] for cmd in SOUND_SINKS if shutil.which(cmd[0])]
    checkout_missing = [name for name in CHECKOUT_REQUIRED if not (root / name).is_file()]
    venv = root / ".venv/bin/python"
    venv_found = venv.is_file() and os.access(venv, os.X_OK)
    home_bin = Path(os.environ.get("STARLIGHT_BIN_DIR") or Path.home() / ".local/bin")
    registered = home_bin / "starlight"
    launcher = registered.is_file() and os.access(registered, os.X_OK)
    ui_path = bool(shutil.which("starlight"))
    version = ".".join(map(str, sys.version_info[:3]))
    platform = safe_label(sys.platform)
    linux = sys.platform.startswith("linux")
    version_match = sys.version_info[:2]==(3,11)
    systemd = tools["systemctl"] and tools["systemd-analyze"]
    facts = [
        (f"OS: {platform} | Python: {version} ({safe_label(sys.executable)})", linux and version_match),
        ("Python 3.11 on PATH: " + ("yes" if tools["python3.11"] else "no") +
         " | checkout venv: " + ("present, version untested" if venv_found else "missing"), True),
        (f"Git: {'found' if tools['git'] else 'missing'} | curl: {'found' if tools['curl'] else 'missing'}", True),
        ("systemd tools: " + ("found; session not checked" if systemd else "missing one or both"), systemd),
        ("Sound players: " + (", ".join(audio) + " (not tested)" if audio else "none; optional"), True),
        ("Checkout files: " + ("present" if not checkout_missing else "incomplete"), not checkout_missing),
        ("Checkout launcher: " + ("found" if "bin/starlight" not in checkout_missing else "missing") +
         " | user launcher: " + ("registered" if launcher else "not registered") +
         " | on PATH: " + ("yes" if ui_path else "no"), True),
    ]
    actions = []
    if not linux:actions.append("Use a Linux host for the real installer.")
    if venv_found and not version_match:
        actions.append("Checkout venv version untested. If it is not Python 3.11, pass --python PATH.")
    elif not version_match and tools["python3.11"]:
        actions.append("Python 3.11 is on PATH (version not run); the preview uses a different interpreter.")
    elif not version_match:
        actions.append("Install Python 3.11 with venv support, or pass install.sh --python PATH.")
    if checkout_missing:
        actions.append("Restore the complete checkout. Missing: " + ", ".join(checkout_missing) + ".")
    if not tools["git"]:
        actions.append("Git is needed to fetch a checkout, not to reuse a complete local one.")
    if not tools["curl"]:
        actions.append("curl is needed for the published bootstrap command, not the local script.")
    if not systemd:
        actions.append("Full local voice setup needs systemctl and systemd-analyze; UI-only does not.")
    if launcher and not ui_path:
        actions.append("Use the full user-launcher path or add its directory to PATH.")
    if not actions:
        actions.append("No obvious missing tools or files. Packages and services have not been tested.")
    return facts, actions


def print_inspection(source):
    facts, actions = inspect_host(source)
    print("STARLIGHT ORBIT | REAL HOST INSPECTION (read-only)")
    print(terminal_probe())
    for label, _ in facts:
        print(label)
    print("\nSuggested next steps:")
    for action in actions:
        print("- "+action)
    print("No helper commands run, network used, services queried, or files changed.")


def review_defaults(plan):
    return [plan=="ui", False]


def make_plan(plan, options=None):
    title, desc, result, command, phases = PLANS[plan]
    extra, report = review_defaults(plan) if options is None else options
    if plan=="ui" and not extra:
        command = "bash install.sh"
    if plan=="ui" and extra:
        phases = phases + (("APP HANDOFF", "Preview an onboarding launch after the real installer exits.", .85, 3),)
    elif plan=="voice" and extra:
        phases = phases + (("SERVICE MAP", "Preview ASR, language model, and TTS connections; starts nothing.", .85, 3),)
    elif plan=="doctor" and extra:
        phases = phases + (("PATH REVIEW", "Preview isolated Python and launcher destination paths.", .85, 3),)
    if report:
        phases = phases + (("RECEIPT TRACE", "Include all simulated gate names in the exit receipt.", .70, 3),)
    return title, desc, result, command, phases


OPTION_NAMES = {
    "ui": ("Open UI after install", "Include gate trace"),
    "voice": ("Preview service map", "Include gate trace"),
    "doctor": ("Preview runtime paths", "Include gate trace"),
}
def receipt(plan, recovered=False, persona=0, options=None):
    _, _, result, cmd, phases = make_plan(plan, options)
    drill = "Recovered after one simulated retry." if recovered else "No recovery drill executed."
    lines = [f"STARLIGHT ORBIT — {result} [SIMULATED]",
             f"Setup receipt: {len(phases)} simulated gates complete | {SKIN_NAMES[persona]}",
             drill, f"Real next command: {cmd}"]
    if plan=="voice":lines.append("Help only; see docs/INSTALL.md for the required model and runtime paths.")
    if options and options[1]:lines.append("Gate trace: " + " > ".join(p[0] for p in phases))
    lines.append("Preview only. Nothing was installed or changed.")
    return "\n".join(lines)

def form(args):
    outline = "Starlight Orbit | installer preview (simulation only)"
    print(outline, "\nNo packages, downloads, files, or services are changed.", sep="\n")
    profile = args.profile
    if profile is None and os.isatty(3) and sys.stdout.isatty():
        print("\nChoose a setup path:")
        for i, name in enumerate(CHOICES, 1):
            print(f" {i}  {PLANS[name][0]:12} {PLANS[name][1]}")
        print(" q  Quit")
        with os.fdopen(os.dup(3), "r", encoding="utf-8") as user:
            while True:
                print("Selection [1]: ", end="", flush=True)
                line = user.readline()
                if not line or line.strip().lower() == "q":
                    print("Preview closed. Nothing changed.")
                    return
                item = line.strip() or "1"
                if item in ("1", "2", "3"):
                    profile = CHOICES[int(item)-1]
                    break
    profile = profile or "ui"
    _, _, _, _, phases = make_plan(profile)
    if args.sound:print('Sound is muted in plain output.')
    if args.drill:
        print(f"\n 01  [BLOCKED SIMULATED]  FLIGHT CHECK\n     {DRILL_REASON}\n     {DRILL_FIX} {DRILL_HINT}")
        print("     Plain replay: acknowledge blocker, select the Python 3.11 fixture, retry.")
    for index, (phase, detail, _, _) in enumerate(phases, 1):
        print(f"\n {index:02}  [OK SIMULATED]  {phase}\n     {detail}")
    print("\n"+receipt(profile,args.drill,PERSONAS.index(args.persona)))

def palette(phase, truecolor, persona=0, blocked=False):
    table = BLOCKED_COLORS if blocked else SKINS[persona][phase]
    if truecolor:
        return tuple(ESC+"38;2;%d;%d;%dm" % value for value in table[:4])
    return tuple(ESC+f"38;5;{value}m" for value in table[4])

def width(s):
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)

def fit(s, size):
    if size <= 0:
        return ""
    if width(s) <= size:
        return s
    while s and width(s) >= size:
        s = s[:-1]
    return s + "…"

def bar(v, length, inks, t, motion=True):
    position = v * length
    chunks = []
    for i in range(length):
        if i >= position:
            ink, c = inks[0], "─"
        elif i+1 > position and v < 1:
            ink, c = inks[3], "╸"
        else:
            glint = int(t*13) % (length+10) - 5
            ink, c = (inks[3] if motion and 0 <= glint-i <= 2 else inks[2]), "━"
        chunks.append(ink+c)
    return "".join(chunks)+RESET

def orb(cols, rows, t, phase, inks, state="run", stage="", progress=.50):
    """Supersampled Braille display. Each phase has its own instrument and silhouette."""
    dots = [[0] * cols for _ in range(rows)]
    energy = [[0] * cols for _ in range(rows)]
    cx, cy = cols-0.5, rows*2-0.5
    xmag, ymag = cx*.84, cy*.83
    dotbits = ((1,8),(2,16),(4,32),(64,128))
    def pixel(x,y,val):
        x, y = round(cx+x*xmag), round(cy+y*ymag)
        if 0 <= x < cols*2 and 0 <= y < rows*4:
            row,col = y//4,x//2
            dots[row][col] |= dotbits[y%4][x%2]
            energy[row][col] = max(energy[row][col],val)

    def line(x,y,u,v,val,steps=24):
        for i in range(steps+1):
            p=i/steps
            pixel(x+(u-x)*p,y+(v-y)*p,val)

    def path(curve,shade,steps=88):
        for i in range(steps):
            a=TAU*i/steps
            val=shade(a,i)
            if val>=0:pixel(*curve(a),val)

    def ring(r,shade,ratio=1,tilt=0,x=0,y=0):
        c,s=math.cos(tilt),math.sin(tilt)
        def arc(a):
            h,v=r*math.cos(a),r*ratio*math.sin(a)
            return x+h*c-v*s,y+h*s+v*c
        path(arc,shade)
        return arc

    def hot(a,speed,tail=.55,offset=0):
        d=(speed*t+offset-a)%TAU
        return 3 if d<.18 else 2 if d<tail else 0

    def polygon(points,val):
        for a,b in zip(points,points[1:]+points[:1]):
            line(*a,*b,val,steps=16)

    # Sparse points create a stable backdrop, never full-screen brightness or noise.
    for i in range(32):
        x=((i*73+11)%127)/63-1
        y=((i*89+7)%131)/65-1
        if x*x+y*y>1.:pixel(x,y,0)

    if state=="boot":
        # A lens opens from a thin horizontal slit; interrupted rings acquire lock.
        lift=.14+.72*min(1,t/.95)
        for n,r in enumerate((1,.83,.53)):
            ring(r,lambda a,i:hot(a,3.2,.9,n) if (i//8+n)%4 else -1,
                 ratio=lift if n%2==0 else lift*.6,tilt=(n-1)*(.8-lift*.55))
        line(-.57,0,.57,0,1)
        for x,y in ((0,.49),(0,-.49),(.75,0),(-.75,0)):
            pixel(x,y,2 if lift>.6 else 0)
        pixel(0,0,3)
    elif state=="blocked":
        # An interrupted warning ring and a steady exclamation, no flashing.
        ring(.97,lambda a,i:1 if i%17<12 else -1)
        polygon([(0,-.72),(.77,.55),(-.77,.55)],2)
        line(0,-.37,0,.12,3,16)
        pixel(0,.33,3)
    elif state=="done":
        # Iridescent outer halo with a stationary verification check at its center.
        ring(.95,lambda a,i:hot(a,.95,1.)+bool(i%8<5) if hot(a,.95,1.)<3 else 3)
        ring(.79,lambda a,i:1 if i%9<3 else -1)
        line(-.39,-.02,-.14,.27,3)
        line(-.14,.27,.45,-.35,3)
        for k in range(8):
            a=TAU*k/8
            pixel(1.06*math.cos(a),1.06*math.sin(a),1)
    elif state=="review":
        # Two offset rings align on a central plan-selection reticle.
        for n in (-1,1):
            arc=ring(.69,lambda a,i:hot(a,.92,.85,n) if i%17<13 else -1,
                     ratio=.64,tilt=n*.64,x=n*.19)
            pixel(*arc(t*.92+n),3)
        polygon([(0,-.29),(.32,0),(0,.29),(-.32,0)],2)
        for x,y in ((0,-.96),(0,.96),(-.98,0),(.98,0)):pixel(x,y,2)
    elif state=="choose":
        # The idle console has three gimbal planes and slow-moving satellites.
        for n,r in enumerate((.97,.82,.62)):
            arc=ring(r,lambda a,i:hot(a,.55+n*.31,.72,n) if (i//6)%5!=4 else -1,
                     ratio=.33+n*.17,tilt=n*.92+.08*math.sin(t+n))
            pixel(*arc(t*(.55+n*.31)+n),3)
        ring(.13,lambda a,i:2)
        pixel(0,0,3)
    elif stage=="APP HANDOFF":
        # A target viewport blooms over a launch horizon.
        r=.64+.12*math.cos(t*1.9)
        ring(.97,lambda z,i:hot(z,1.1,.85) if i%13<10 else -1,ratio=.74,tilt=.39)
        polygon([(-r,-.5),(r,-.5),(r,.39),(-r,.39)],2)
        line(-r,-.34,r,-.34,1,30)
        for x in (-.53,-.43,-.33):pixel(x,-.42,3)
        line(-.45,.71,.45,.71,2)
        line(0,.39,0,.71,2)
        for x in (-.7,.7):pixel(x,.71,3)
    elif stage=="SERVICE MAP":
        # Three phantom devices follow a projected orbit with one relay active.
        for i in range(3):
            z=TAU*i/3+t*.42
            x,y=.75*math.cos(z),.62*math.sin(z)
            line(0,0,x,y,1,18)
            ring(.18,lambda a,j:hot(a,2,.8,i) if j%7<5 else -1,x=x,y=y)
            u=(t*1.1+i/3)%1
            pixel(x*u,y*u,3)
        ring(.23,lambda a,i:hot(a,1.4,.61),ratio=.77)
        pixel(0,0,3)
    elif stage=="PATH REVIEW":
        ring(.88,lambda z,i:1 if i%8<3 else -1,ratio=.72,tilt=-.47)
        for side in (-1,1):
            line(-.74,0,-.23,0,2)
            line(-.23,0,.25,side*.57,2)
            line(.25,side*.57,.80,side*.57,2)
            q=(t*.77+(0 if side==-1 else .35))%1
            x,y=(-.23+q/.65*.48,side*.57*q/.65) if q<=.65 else (.25+(q-.65)*1.57,side*.57)
            pixel(x,y,3)
            pixel(x,y+.17*side,2)
            ring(.10,lambda a,i:hot(a,1.6,.68),x=.82,y=side*.57)
    elif stage=="RECEIPT TRACE":
        for i,y in enumerate((-.57,-.29,0,.29,.57)):
            p=math.sin(t*2.7-.8*i)*.27
            line(-.64,y,.57+p,y,2 if i==int(t*2.5)%5 else 1)
            pixel(-.74,y,3)
        ring(.92,lambda z,i:hot(z,1.4,.88) if i%8<5 else -1,ratio=.57,tilt=-.63)
        line(.88,-.59,.88,.59,1)
        y=(int(t*4)%5-2)*.29
        line(.82,y,.97,y,3,7)
    elif phase==0:
        # Scan rings with a fine multi-ray radar fan, range marks and returns.
        a=1.7*t-.76
        for r in (.28,.57,.86,1.01):
            ring(r,lambda z,i:hot(z,1.7,.98,-.76) if i%8<7 else -1)
        for tail in range(6):
            z=a-.11*tail
            r=.88-.045*tail
            line(0,0,r*math.cos(z),r*math.sin(z),2 if tail==0 else 0,20)
        for k in range(16):
            z=TAU*k/16
            rin=.89 if k%4==0 else .99
            line(rin*math.cos(z),rin*math.sin(z),1.07*math.cos(z),1.07*math.sin(z),1,6)
        for x,y in ((-.36,-.39),(.48,.20),(.16,.73)):
            tone=3 if (a-math.atan2(y,x))%TAU<.58 else 1
            pixel(x,y,tone);pixel(x+.035,y,tone)
        ring(.08,lambda z,i:2)
    elif phase==1:
        # Tilted warp hoops travel down a perspective tunnel into a source portal.
        vanishing=(-.48,-.12)
        far=(.59,.04)
        for side in (-1,1):
            line(*vanishing,far[0]+.46,side*.88,1,36)
            line(*vanishing,far[0]+.32,side*.63,0,34)
        for n in range(7):
            f=((t*.38+n/7)%1)**1.68
            r=.08+f*.59
            x=vanishing[0]+f*(far[0]-vanishing[0])
            y=vanishing[1]+f*(far[1]-vanishing[1])
            curve=ring(r,lambda z,i:hot(z,2.3,.75) if i%11<9 else -1,
                       ratio=1.35,tilt=.24,x=x,y=y)
            pixel(*curve(t*(1.4+n*.07)),3)
        ring(.16,lambda z,i:hot(z,2.3,.80),ratio=1.52,x=vanishing[0],y=vanishing[1])
        pixel(*vanishing,3)
    elif phase==2:
        # An assembly arm lays three independently rotating rings onto a hex core.
        for n,r in enumerate((.98,.75,.49)):
            direction=1 if n%2==0 else -1
            tip=t*(.66+n*.26)*direction+n*.51
            curve=ring(r,lambda a,i:hot(a,(.66+n*.26)*direction,1.,n*.51) if (i//5+n)%5 else -1,
                       ratio=.65+.12*n,tilt=direction*.22*n)
            pixel(*curve(tip),3)
            if n==1:line(0,0,*curve(tip),1,20)
        d=.27+.06*progress
        poly=[(d*math.cos(TAU*k/6),d*math.sin(TAU*k/6)) for k in range(6)]
        polygon(poly,2)
        for x,y in poly:pixel(x,y,3)
        for y in (-1,1):line(-.66,y*.83,.66,y*.83,0,30)
        pixel(0,0,3)
    else:
        # Verification brackets tighten as the optical lock's scan completes.
        r=.72-.20*progress
        for side in (-1,1):
            for y in (-1,1):
                x0=side*(r+.18); y0=y*(r+.15)
                line(x0,y0,x0-side*.25,y0,2,12)
                line(x0,y0,x0,y0-y*.28,2,12)
        polygon([(0,-r),(r,0),(0,r),(-r,0)],2)
        ring(.98,lambda z,i:hot(z,.87,.80) if i%17<11 else -1,ratio=.68,tilt=.48)
        y=r*.74*math.sin(2.8*t)
        w=max(.12,r-abs(y))
        line(-w,y,w,y,3)
        for x,y in ((.92,0),(-.92,0),(0,.92),(0,-.92)):pixel(x,y,1)

    # Adjacent cells with the same ink share one ANSI sequence.
    lines=[]
    for row, hues in zip(dots, energy):
        pieces=[]; prior=-1
        for value, hue in zip(row,hues):
            idx=hue if value else prior
            if idx!=prior:
                pieces.append(inks[idx]);prior=idx
            pieces.append(chr(0x2800+value) if value else " ")
        lines.append("".join(pieces)+RESET)
    return lines


class KeyDecoder:
    """Reassemble cursor keys that can arrive in multiple reads over SSH."""
    sequences={"\x1b[A":"up","\x1b[B":"down","\x1b[C":"right","\x1b[D":"left",
               "\x1b[5~":"pgup","\x1b[6~":"pgdn","\x1b[H":"home","\x1b[F":"end",
               "\x1bOA":"up","\x1bOB":"down","\x1bOC":"right","\x1bOD":"left",
               "\x1bOH":"home","\x1bOF":"end"}
    def __init__(self):
        self.pending=""
        self.since=None
        self.pasted=False

    def feed(self,data,now):
        self.pending+=data.decode("utf-8","ignore")
        out=[]
        while self.pending:
            b=self.pending
            if b.startswith("\x1b[200~"):
                self.pasted=True;self.pending=b[6:];self.since=None;continue
            if b.startswith("\x1b[201~"):
                self.pasted=False;self.pending=b[6:];self.since=None;continue
            if not b.startswith("\x1b"):
                if not self.pasted:out.append(b[0])
                self.pending=b[1:];self.since=None;continue
            key=next((k for k in self.sequences if b.startswith(k)),None)
            if key:
                if not self.pasted:out.append(self.sequences[key])
                self.pending=b[len(key):];self.since=None;continue
            if b.startswith("\x1b["):
                # Ignore unknown terminal control sequences rather than treating payload as keys.
                final=next((i for i,c in enumerate(b[2:],2) if "@"<=c<="~"),None)
                if final is not None:
                    self.pending=b[final+1:];self.since=None;continue
            elif b not in ("\x1b","\x1bO"):
                if not self.pasted:out.append("\x1b")
                self.pending=b[1:];self.since=None;continue
            if self.since is None:self.since=now
            if now-self.since<.075:break
            if b=="\x1b" and not self.pasted:out.append(b)
            self.pending="";self.since=None
        return out

class Display:
    def __init__(self, args):
        self.args=args
        self.choice=CHOICES.index(args.profile) if args.profile else 0
        self.elapsed=0.0
        self.tick=0.0
        self.last_frame=None
        self.mode="choose"
        self.paused=False
        self.motion=not args.reduced_motion
        self.fps=args.fps
        self.keys=KeyDecoder()
        self.quit=False
        self.summary=None
        self.truecolor=os.environ.get("COLORTERM","") in ("truecolor","24bit")
        self.done_at=None
        self.telemetry=False
        self.boot_t=0.0
        self.after_boot="choose"
        self.persona=PERSONAS.index(args.persona)
        self.drill=args.drill
        self.recovered=False
        self.acknowledged=False
        self.notice=""
        self.option_sets={plan:review_defaults(plan) for plan in CHOICES}
        self.option=0
        self.help=False
        self.help_offset=0
        self.host=None
        self.host_offset=0
        self.sound=Sound(args.sound)
        self.sounded_phase=None
        self.flight_log=[]
        self.log_pos=None
        self.flight_started=None

    def record(self, title, detail):
        start=self.flight_started
        stamp=max(0., time.monotonic()-start) if start is not None else 0.
        self.flight_log.append((stamp,title,detail))
        if len(self.flight_log)>48:self.flight_log.pop(0)

    @property
    def plan(self):
        return CHOICES[self.choice]

    @property
    def options(self):
        return self.option_sets[self.plan]

    def begin(self):
        self.mode="run";self.elapsed=0.0;self.paused=False;self.summary=None;self.done_at=None
        self.recovered=False;self.acknowledged=False;self.notice=""
        self.sound.cue("launch", self.persona);self.sounded_phase=0
        self.flight_log.clear()
        self.flight_started=time.monotonic()
        self.record("RUN STARTED",PLANS[self.plan][0]+" profile. This run changes nothing.")
        self.record(FLIGHT[0],FLIGHT[1])

    def block(self):
        self.elapsed=DRILL_AT;self.mode="blocked";self.paused=False
        self.acknowledged=False;self.notice=""
        self.sound.cue("alarm", self.persona)
        self.record("PREFLIGHT BLOCKED",DRILL_REASON+". "+DRILL_FIX)

    def boot(self,after="choose"):
        self.mode="boot";self.boot_t=0.0;self.after_boot=after
        self.sound.cue("wake", self.persona)

    def finish_boot(self):
        if self.after_boot=="run":self.begin()
        else:self.mode=self.after_boot

    def key(self,key):
        if key in ("q","Q","\x04"):
            self.quit=True;return
        if key in ("f","F"):
            choices=(12,24,36)
            self.fps=choices[(choices.index(self.fps)+1)%len(choices)]
            return
        if key in ("k","K"):
            self.sound.toggle(self.persona);return
        if key in ("l","L") and self.host is None and not self.help:
            self.log_pos=(max(0,len(self.flight_log)-1) if self.log_pos is None else None)
            return
        if self.log_pos is not None:
            if key in ("\x1b","\r","\n"):self.log_pos=None
            elif key in ("up","left","pgup"):self.log_pos=max(0,self.log_pos-(4 if key=="pgup" else 1))
            elif key in ("down","right","pgdn","j"):self.log_pos=min(max(0,len(self.flight_log)-1),self.log_pos+(4 if key=="pgdn" else 1))
            elif key=="home":self.log_pos=0
            elif key=="end":self.log_pos=max(0,len(self.flight_log)-1)
            return
        if key in ("i","I"):
            if self.host is None:
                self.help=False
                self.host=inspect_host(self.args.source)
                self.host_offset=0
            else:self.host=None
            return
        if self.host is not None:
            if key in ("\x1b","\r","\n"):self.host=None
            elif key in ("up","left"):self.host_offset=max(0,self.host_offset-1)
            elif key in ("down","right","j","\t"):self.host_offset+=1
            elif key=="home":self.host_offset=0
            elif key=="end":self.host_offset=99999
            elif key=="pgup":self.host_offset=max(0,self.host_offset-5)
            elif key=="pgdn":self.host_offset+=5
            return
        if key in ("?","h","H"):
            self.help=not self.help;self.help_offset=0;return
        if self.help:
            if key in ("\x1b","\r","\n"," "):self.help=False
            elif key=="up":self.help_offset=max(0,self.help_offset-1)
            elif key in ("down","j","\t"):self.help_offset+=1
            elif key=="home":self.help_offset=0
            elif key=="end":self.help_offset=99999
            elif key=="pgup":self.help_offset=max(0,self.help_offset-5)
            elif key=="pgdn":self.help_offset+=5
            return
        if key in ("m","M"):
            self.motion=not self.motion;return
        if key in ("p","P"):
            self.persona=1-self.persona;return
        if key in ("x","X") and self.mode in ("choose","review","done"):
            self.drill=not self.drill
            if self.mode=="done":
                self.mode="choose";self.summary=None
            return
        if self.mode=="blocked":
            if key in ("a","A"):
                if not self.acknowledged:self.record("MOCK FIXTURE SELECTED","Selected the simulated Python 3.11 fixture; no interpreter was run.")
                self.acknowledged=True;self.notice="Python 3.11 fixture selected."
            elif key in ("r","R"):
                if self.acknowledged:
                    self.recovered=True;self.elapsed=0.0;self.mode="run";self.notice=""
                    self.sound.cue("retry", self.persona);self.sounded_phase=0
                    self.record("PREFLIGHT RETRIED","Restarted the simulation at gate 1 with the compatible fixture.")
                else:self.notice="Acknowledge first: press A."
            elif key in ("c","C","\x1b"):
                self.record("DRILL CANCELLED","Returned to profile selection. No commands ran.")
                self.mode="choose";self.summary=None;self.notice=""
            return
        if self.mode=="boot":
            if key in ("\x1b","\r","\n"," ","b","B","s","S"):
                self.finish_boot()
            elif key in ("1","2","3"):
                self.choice=int(key)-1;self.mode="choose"
            return
        if key in ("b","B") and self.mode in ("choose","done"):
            self.boot(self.mode);return
        if key in ("t","T","\t") and self.mode in ("choose","run","done"):
            self.telemetry=not self.telemetry;return
        if key == "\x1b" or (self.mode=="review" and key in ("b","B")):
            if self.mode!="choose":
                self.mode="choose";self.summary=None
            else:self.quit=True
            return
        if self.mode=="choose":
            previous=self.choice
            if key in ("up","left"):self.choice=(self.choice-1)%3
            elif key in ("down","right","j"):self.choice=(self.choice+1)%3
            elif key in ("1","2","3"):
                self.choice=int(key)-1
            elif key in ("\r","\n"," "):
                self.mode="review";self.option=0
                self.sound.cue("review", self.persona)
            if self.choice!=previous:self.sound.cue("select", self.persona)
        elif self.mode=="review":
            if key in ("up","down","j","\t"):self.option=1-self.option
            elif key in ("left","right"," ","1","2"):
                i=int(key)-1 if key in ("1","2") else self.option
                self.option=i
                self.options[i]=not self.options[i]
                self.sound.cue("select", self.persona)
            elif key in ("\r","\n"):self.begin()
        elif self.mode=="run":
            if key==" ":
                self.paused=not self.paused
                self.record("RUN PAUSED" if self.paused else "RUN RESUMED","The simulation clock was "+("held." if self.paused else "resumed."))
            elif key in ("s","S"):
                if self.drill and not self.recovered:self.block()
                else:
                    self.record("PROGRESS SKIPPED","Advanced to the receipt without playing the remaining gate scenes.")
                    self.elapsed=sum(x[2] for x in make_plan(self.plan,self.options)[4])
                    self.paused=False
        elif self.mode=="done":
            if key in ("r","R"):self.begin()
            elif key in ("\r","\n"," "):self.quit=True

    def host_frame(self,w,h):
        facts, actions=self.host
        inks=palette(0,self.truecolor,self.persona)
        title=fit("REAL HOST INSPECTION",w)
        footer=fit("I/Esc Back · ↑/↓ Scroll" if w<32 else "↑/↓ Scroll   I/Esc Back   Q Quit",w)
        rows=[inks[3]+title+RESET,
              inks[1]+fit("READ-ONLY · NO SETUP EXECUTED   |   AUDIO "+self.sound.label(),w)+RESET]
        entries=[(terminal_probe(),2)]+[(label,2 if okay else 3) for label,okay in facts]
        entries += [("",1),("SUGGESTED NEXT STEPS",3)]+[(action,2) for action in actions]
        entries += [("",1), ("Services and packages are not tested.",1)]
        body=[(part,ink) for label,ink in entries for part in
              (textwrap.wrap(label,max(1,w-2)) or [""])]
        available=max(0,h-4)
        self.host_offset=min(self.host_offset,max(0,len(body)-available))
        if available:
            rows.extend(inks[ink]+fit(" "+part,w)+RESET for part,ink in
                        body[self.host_offset:self.host_offset+available])
            rows.extend([""]*(h-2-len(rows)))
        pos=fit(f"Lines {self.host_offset+1}–{min(len(body),self.host_offset+available)} / {len(body)}",w) if available else ""
        rows.extend([inks[1]+pos+RESET,inks[2]+footer+RESET])
        return rows[:h]

    def help_frame(self,w,h):
        inks=palette(0,self.truecolor,self.persona)
        hints=(
            "CHOOSE / Arrows or 1–3 pick a profile; Enter reviews it.",
            "REVIEW / Arrows or Tab move; 1/2 or Space toggle. Enter runs.",
            "RUN / Space pauses; S skips. R replays from the receipt.",
            "I / Inspect real host (read-only).",
            "X / Arm the simulated recovery drill. A accepts, R retries, C cancels.",
            "T / Toggle plan and gate telemetry. B replays the intro.",
            "L / Open the flight recorder. Browse events without advancing the preview.",
            "P / Switch between Moonlight and Zero Two visual skins.",
            "F / Cycle 12, 24 and 36 FPS. M toggles motion.",
            "K / Toggle preview chimes (off by default).",
            "ESC / Back. Q quits. No setup commands run in this preview.",
        )
        body=[part for hint in hints for part in textwrap.wrap(hint,max(1,w-1))]
        height=max(1,h-2)
        self.help_offset=min(self.help_offset,max(0,len(body)-height))
        rows=[inks[3]+fit("KEYBOARD GUIDE",w)+RESET]
        rows.extend(inks[2]+fit(part,w)+RESET for part in body[self.help_offset:self.help_offset+height])
        rows.extend([""]*max(0,h-1-len(rows)))
        footer="↑/↓ scroll · ? close" if w<32 else "↑/↓ scroll · ? close · Q quit"
        rows.append(inks[1]+fit(footer,w)+RESET)
        return rows[:h]

    def log_frame(self,w,h):
        """Focus+context inspection: the wide ledger has a scope and a detail pane."""
        inks=palette(1,self.truecolor,self.persona)
        heading="FLIGHT RECORDER / THIS PREVIEW"
        status=("TIMELINE FROZEN" if self.mode=="run" else "READ-ONLY TIMELINE")
        footer="L/Esc Back · ↑/↓ Select · Q Quit"
        if w<35:footer="L/Esc Back · ↑/↓"
        rows=[inks[3]+fit(heading,w)+RESET,inks[1]+fit(status+"  /  SIMULATED",w)+RESET]
        if not self.flight_log:
            return (rows+["",fit("No run recorded yet.",w),fit("Choose a profile to start.",w),fit(footer,w)])[:h]
        pos=min(self.log_pos,len(self.flight_log)-1)
        stamp,name,detail=self.flight_log[pos]
        body=max(0,h-4)
        wide=w>=74 and body>=5
        if wide:
            left=min(39,w//2)
            right=w-left-5
            start=max(0,min(pos-body//2,len(self.flight_log)-body))
            event_rows=[(str(i+1).rjust(2)+f"  {when:05.1f}s  "+what, i==pos)
                        for i,(when,what,_) in enumerate(self.flight_log) if start<=i<start+body]
            pane=["EVENT DETAIL", f"+{stamp:05.1f}s real elapsed",name,""]+textwrap.wrap(detail,max(1,right))
            for i in range(body):
                label,active=event_rows[i] if i<len(event_rows) else ("",False)
                previous=fit(("▸ " if active else "  ")+label,left)
                gap=" "*max(0,left-width(previous))
                event_detail = fit(pane[i],right) if i<len(pane) else ""
                rows.append(inks[3 if active else 2]+previous+gap+inks[1]+" │ "+
                            inks[3 if i==0 else 2]+event_detail+RESET)
        else:
            # A focused event view leaves room for the detail even at 40x10.
            pane=[name,f"+{stamp:05.1f}s real elapsed",""]+textwrap.wrap(detail,max(1,w-1))
            rows.extend(inks[3 if i==0 else 2]+fit(label,w)+RESET for i,label in enumerate(pane[:body]))
            rows.extend([""]*max(0,body-len(pane)))
        rows.extend((inks[1]+fit(f"{pos+1}/{len(self.flight_log)} EVENTS · NO COMMANDS RUN",w)+RESET,
                     inks[2]+fit(footer,w)+RESET))
        return rows[:h]

    def frame(self,w,h):
        if self.log_pos is not None:return self.log_frame(w,h)
        if self.host is not None:return self.host_frame(w,h)
        if self.help:return self.help_frame(w,h)
        title,desc,result,command,phases=make_plan(self.plan,self.options)
        total=sum(p[2] for p in phases)
        value=min(1,self.elapsed/total)
        phase_index=0; until=self.elapsed
        for i, item in enumerate(phases):
            phase_index=i
            if until<item[2]:break
            until-=item[2]
        label,detail,period,phase=phases[phase_index]
        gate_prog=min(1,max(0,until/period))
        instrument=EXTRA_INSTRUMENTS.get(label,INSTRUMENTS[phase])
        def gate_ink(idx):
            gate=phases[idx]
            return EXTRA_INSTRUMENTS.get(gate[0],INSTRUMENTS[gate[3]])
        prev_gate=gate_ink(phase_index-1)[2] if phase_index else ""
        next_gate=phases[phase_index+1][0] if phase_index+1<len(phases) else "SETUP RECEIPT"
        scene=label if self.mode=="run" else ""
        scene_prog=gate_prog if self.motion else .50
        if self.mode in ("choose","review"):phase=0
        if self.mode=="boot":phase=min(2,int(self.boot_t/.60))
        if self.mode=="done":phase=3
        inks=palette(phase,self.truecolor,self.persona,self.mode=="blocked")
        t=(self.boot_t if self.mode=="boot" else self.tick) if self.motion else .60
        if self.mode=="boot":
            stamp="BOOT / SEQUENCE"
            stage=BOOT[min(2,int(self.boot_t/.60))]
        elif self.mode=="blocked":
            stamp="RECOVERY / REQUIRED"
        elif self.mode=="review":
            stamp="SETUP / REVIEW"
        else:
            stamp="SETUP / TELEMETRY" if self.telemetry and self.mode!="done" else (
                "ORBIT / NAVIGATION" if self.mode=="choose" else "INSTALL / SIM" if self.mode=="run" else "MISSION / COMPLETE")

        if w<28 or h<12:
            if self.mode=="review":
                return [fit(x,w) for x in ("REVIEW / SIMULATION", title,
                    "1 ["+("x" if self.options[0] else " ")+"] "+OPTION_NAMES[self.plan][0],
                    "2 ["+("x" if self.options[1] else " ")+"] Include gate trace",
                    f"{len(phases)} gates · K sound "+self.sound.label(),
                    "Enter run · Esc back · Q")][:h]
            if self.mode=="blocked":
                return [inks[3]+fit("BLOCKED [SIMULATED]",w)+RESET,
                        fit("Python 3.11 needed",w),
                        fit("A choose fixture · R retry" if not self.acknowledged else "Fixture set · R retry",w),
                        fit("C cancel · Q quit",w)][:h]
            return [inks[3]+fit("STARLIGHT / SIMULATION",w)+RESET, "",
                    inks[2]+fit(stage if self.mode=="boot" else title if self.mode=="choose" else result if self.mode=="done" else label,w)+RESET,
                    fit("Enter skip · Q quit" if self.mode=="boot" else "1/2/3 · Enter · Q" if self.mode=="choose" else "Enter / Q" if self.mode=="done" else f"{int(gate_prog*100)}% gate · {int(value*100)}% run",w),
                    fit("PAUSED" if self.paused else instrument[0] if self.mode=="run" else "",w),
                    fit("Space pause · S skip · L log" if self.mode=="run" else "",w)][:h]
        rows=[]
        rows.append(inks[2]+"  ◈  "+ESC+"1m"+fit("STARLIGHT // ORBIT",w-7)+RESET)
        tagline=("  SIMULATION  /  "+SKIN_NAMES[self.persona]+"  /  "+stamp if w>=67
                 else "  SIMULATION  /  "+SKIN_NAMES[self.persona])

        if w>=69:tagline += "   /   AUDIO "+self.sound.label()
        else:tagline += "   /   K SOUND "+self.sound.label()
        rows.extend([inks[1]+fit(tagline,w)+RESET, inks[0]+"─"*(w-1)+RESET, ""])
        def content(max_width,ys):
            p=[]
            def line(txt="",ink=2):
                p.append(inks[ink]+fit(txt,max_width)+RESET if txt else "")
            if self.mode=="review":
                line("REVIEW SETUP PLAN",3)
                line(title+" / SIMULATION ONLY",1)
                for i,name in enumerate(OPTION_NAMES[self.plan],1):
                    active=self.options[i-1]
                    line(("▸ " if i-1==self.option else "  ")+f"{i} [{'x' if active else ' '}] "+name,3 if active else 2)
                line(f"{len(phases)} simulated gates · drill "+("ARMED" if self.drill else "OFF"),1)
                if ys>=8:
                    line("Suggested real command (not run):",1)
                    for part in textwrap.wrap(command,max(1,max_width),break_long_words=False):line(part,3)
                if ys>=10:
                    line()
                    for part in textwrap.wrap(" / ".join(x[0] for x in phases),max(1,max_width),break_long_words=False)[:3]:
                        line(part,2)
                if ys>=13 and title=="LOCAL VOICE":line("Help only; assets are not installed.",1)
            elif self.mode=="boot":
                line("SIGNAL ACQUISITION",1);line()
                line(stage,3)
                if ys>=7:
                    line();line("Indexing the setup preview.",2)
                    line("Local-only · no changes made.",1)
            elif self.mode=="blocked":
                line("PREFLIGHT BLOCKED",3)
                line("SIMULATED RECOVERY DRILL",1)
                line(DRILL_REASON,2)
                line(DRILL_FIX,2)
                if ys>=9:line(DRILL_HINT,1)
                if self.notice:
                    for part in textwrap.wrap(self.notice,max(1,max_width-1))[:2]:line(part,3)
                if ys>=8:
                    line("A  Acknowledge and select fixture",1)
                    line("R  Retry   C  Cancel drill",1)
            elif self.telemetry and self.mode!="done":
                line("SETUP PLAN  /  TELEMETRY",3)
                if ys>=8:line(title+" · SIMULATION ONLY",1)
                line(f"Clock {min(total,self.elapsed):04.1f}s   Gate {max(0,phase_index+1) if self.mode=='run' else len(phases) if self.mode=='done' else 0}/{len(phases)}",2)
                if ys>=10:line()
                for i,item in enumerate(phases):
                    mark=("DONE" if self.mode=="done" or self.mode=="run" and i<phase_index else
                          "LIVE" if self.mode=="run" and i==phase_index else "WAIT")
                    line(f"{i+1:02} {mark}  {item[0]}",3 if mark=="LIVE" else 2 if mark=="DONE" else 1)
                if ys>=10:
                    line()
                    label2,detail2,_,ref=phases[phase_index if self.mode=="run" else 0 if self.mode=="choose" else len(phases)-1]
                    for part in textwrap.wrap(detail2,max(1,max_width-1))[:2]:
                        line(part,1)
                    if ys>=13:line("Files, models and services: unchanged.",1)
            elif self.mode=="choose":
                line("SELECT A SETUP PROFILE",3);line()
                for i,k in enumerate(CHOICES):
                    line(("▸" if i==self.choice else "·")+f" 0{i+1}  "+PLANS[k][0],3 if i==self.choice else 1)
                    if ys>=9 and max_width>=33:line("      "+PLANS[k][1],1)
                marker="RECOVERY DRILL: "+("ARMED" if self.drill else "OFF")+"  [X]"
                if ys<9:
                    p.insert(1,inks[1]+fit(marker,max_width)+RESET)
                else:
                    line();line(marker,3 if self.drill else 1)
                if ys>=12:line("Preview only. Nothing changes.",1)
            elif self.mode=="run":
                line(f"{phase_index+1:02} / {len(phases):02}    {label}",3)
                line("CHANNEL PAUSED" if self.paused else "ACTIVE GATE / SIMULATION",1)
                line(f"GATE {int(gate_prog*100):3d}%  /  RUN {int(value*100):3d}%",2)
                line(instrument[0],3)
                if ys>=6:
                    for part in textwrap.wrap(detail,max(1,max_width))[:2]:line(part,1)
                if ys>=8:
                    if prev_gate:line("PASS / "+prev_gate,2)
                    line("NEXT / "+next_gate,2)
                if ys>=13:
                    line()
                    line("FLIGHT PATH  "+" ".join("✓" if i<phase_index else "▸" if i==phase_index else "·" for i in range(len(phases))),1)
            else:
                line(result,3)
                line("SETUP RECEIPT  /  PREVIEW ONLY",1)
                line(f"{len(phases)} simulated gates complete.",2)
                if ys>=7:line("Recovery: 1 retry completed." if self.recovered else "Recovery: not exercised.",1)
                line("Real next command (copy on exit):",1)
                for part in textwrap.wrap(command,max(1,max_width),break_long_words=False):line(part,2)
                if ys>=10:
                    line()
                    line("Help only; no assets installed." if title=="LOCAL VOICE" else "Files, models and services unchanged.",1)
            return (p+[""]*ys)[:ys]
        body=max(4,h-10)
        if w>=64 and body>=6:
            ow=min(47,max(25,w//2-4)); ph=min(body,15)
            panel=self.mode=="run" and body>=12 and not self.telemetry
            if panel:
                ph=min(ph,body-2)
            art=orb(ow,ph,t,phase,inks,self.mode,scene,scene_prog)
            if panel:
                panel_head=fit(f"SCENE  {phase_index+1:02}/{len(phases):02}   {instrument[0]}",ow)
                panel_tail=fit(instrument[1],ow)
                art=[inks[3]+panel_head.center(ow)+RESET,*art,inks[2]+panel_tail.center(ow)+RESET]
                ph=len(art)
            right=content(w-ow-6,body)
            pad="  "
            offset=max(0,(body-ph)//2)
            for i in range(body):
                left=art[i-offset] if offset<=i<offset+ph else " "*ow
                rows.append(pad+left+"   "+right[i])
        else:
            spare=body-(8 if self.mode=="run" else 6)
            ph=0 if self.telemetry or self.mode in ("blocked","review") else min(8,max(0,spare))
            if ph>=3:
                ow=min(37,w-3)
                rows.extend(" "*((w-ow)//2)+line for line in orb(ow,ph,t,phase,inks,self.mode,scene,scene_prog))
            else:ph=0
            rows.extend(" "+line for line in content(w-2,body-ph))
        rows.append("")
        if self.mode=="boot":
            value=min(1,self.boot_t/BOOT_TIME)
        percentage=100 if self.mode=="done" else int(value*100)
        if self.mode not in ("choose","review"):
            bw=min(42,max(10,w-15))
            rows.append("  "+bar(value,bw,inks,t,self.motion)+inks[3]+f"   {percentage:3d}%"+RESET)
        else:
            rows.append(inks[0]+"─"*(w-1)+RESET)
        if self.mode=="boot":foot="Enter/Esc skip  P persona  M motion  Q quit"
        elif self.mode=="choose":foot="↑/↓ Enter  I host  X drill  P skin  T plan  B boot  K audio  ? help  Q"
        elif self.mode=="review":foot="↑/↓ Space toggle  Enter run  Esc back  I host  X drill  K audio  ? help"
        elif self.mode=="run":foot="Space pause  S skip  L recorder  T plan  P skin  M motion  Esc back  Q"
        elif self.mode=="blocked":foot="A acknowledge  R retry  C cancel  P persona  Q quit"
        else:foot="Enter/Q exit  L recorder  R replay  X drill  P persona  B boot  Esc back"
        if w<57 and self.mode!="boot":
            foot={"choose":"1–3 Enter · I host · X drill · ? · Q",
                  "run":"Space pause · S skip · L log · T · Q",
                  "review":"1/2 toggle · Enter run · Esc back · ?",
                  "blocked":"A acknowledge · R retry · C cancel · Q",
                  "done":"Enter exit · L log · R replay · X · Q"}[self.mode]
        if not self.motion:foot="STATIC   "+foot
        elif w>=74:foot=f"{self.fps} FPS | "+foot
        rows.extend([inks[1]+" "+fit(foot,w-2)+RESET, inks[0]+"─"*(w-1)+RESET])
        return rows[:h]

    def draw(self):
        size=shutil.get_terminal_size(fallback=(80,24))
        frame=(size.columns,size.lines,self.frame(max(1,size.columns-1),size.lines))
        prev=self.last_frame
        full=not prev or prev[:2]!=frame[:2]
        out=[ESC+"2J"] if full else []
        for i,row in enumerate(frame[2],1):
            if full or i>len(prev[2]) or row!=prev[2][i-1]:
                out.extend((f"{ESC}{i};1H",row,RESET,ESC+"K"))
        if not full:
            for i in range(len(frame[2])+1,len(prev[2])+1):out.append(f"{ESC}{i};1H{ESC}K")
        if out:
            sys.stdout.write("".join(out));sys.stdout.flush()
        self.last_frame=frame

    def run(self):
        if self.args.fast or self.args.no_intro or self.args.reduced_motion:
            if self.args.profile:self.begin()
            else:self.sound.cue("wake", self.persona)
        else:
            self.boot("run" if self.args.profile else "choose")
        old=termios.tcgetattr(3)
        tty.setcbreak(3)
        t=time.monotonic()
        try:
            sys.stdout.write(ALT_ON);sys.stdout.flush()
            while not self.quit:
                now=time.monotonic(); dt=now-t;t=now
                if self.motion and not self.paused and self.log_pos is None:self.tick+=min(dt,.12)
                if self.mode=="boot" and self.host is None and self.log_pos is None:
                    self.boot_t+=dt
                    if self.boot_t>=BOOT_TIME:self.finish_boot()
                if self.mode=="run" and not self.paused and not self.help and self.host is None and self.log_pos is None:
                    self.elapsed+=dt*(12 if self.args.fast else 1)
                    if self.drill and not self.recovered and self.elapsed>=DRILL_AT:
                        self.block()
                    else:
                        elapsed=self.elapsed
                        for index, gate in enumerate(make_plan(self.plan,self.options)[4]):
                            elapsed-=gate[2]
                            if elapsed<0:
                                if index != self.sounded_phase:
                                    self.sound.cue("phase",self.persona)
                                    self.sounded_phase=index
                                    self.record(gate[0],gate[1])
                                break
                        else:
                            self.mode="done";self.summary=self.plan;self.done_at=now
                            self.sound.cue("done",self.persona)
                            self.record("RECEIPT READY","Preview ended. No system changes were made.")
                self.sound.tick(now)
                self.draw()
                if self.args.fast and not self.drill and self.host is None and self.log_pos is None and self.mode=="done" and self.done_at is not None and now-self.done_at>.18:
                    break
                active=self.motion and not self.paused and not self.help and self.host is None and self.log_pos is None
                interval=1/self.fps if active else .10
                wait=max(0.,interval-(time.monotonic()-now))
                if self.keys.pending:wait=min(wait,.025)
                data=b""
                if select.select([3],[],[],wait)[0]:
                    data=os.read(3,128)
                    if not data:break
                for key in self.keys.feed(data,time.monotonic()):self.key(key)
        finally:
            try:self.sound.stop()
            finally:
                termios.tcsetattr(3,termios.TCSANOW,old)
                sys.stdout.write(ALT_OFF);sys.stdout.flush()
        if self.summary:
            print(receipt(self.summary,self.recovered,self.persona,self.options))
        else:
            print("Preview only. Nothing was installed or changed.")

def main():
    parser=argparse.ArgumentParser(prog="bash scripts/orbit-demo.sh",
        description="Starlight Orbit // interactive installation simulation. No system changes.")
    parser.add_argument("--profile",choices=CHOICES,help="open a profile directly")
    parser.add_argument("--plain",action="store_true",help="disable animation and color")
    parser.add_argument("--fast",action="store_true",help="fast simulated progress without the boot sequence")
    parser.add_argument("--no-intro",action="store_true",help="start immediately, skipping the boot animation")
    parser.add_argument("--persona",choices=PERSONAS,default="moonlight",help="select a visual skin; no model changes")
    parser.add_argument("--drill",action="store_true",help="arm a simulated Python-version blocker")
    parser.add_argument("--sound",action="store_true",help="opt in to synthesized event chimes (K toggles in UI)")
    parser.add_argument("--inspect",action="store_true",help="print real read-only host readiness and exit")
    parser.add_argument("--fps",type=int,choices=(12,24,36),default=24,help="animation cadence (F cycles during preview)")
    parser.add_argument("--reduced-motion",action="store_true",help="start static and skip the animated intro")
    args=parser.parse_args(sys.argv[2:])
    args.source=sys.argv[1]
    if args.inspect:
        print_inspection(args.source)
        return
    if (args.plain or "NO_COLOR" in os.environ or os.environ.get("TERM","dumb")=="dumb"
            or not os.isatty(3) or not sys.stdout.isatty()
            or "utf" not in (sys.stdout.encoding or "").lower()):
        form(args)
        return
    def cancelled(_signum,_frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,cancelled)
    try:Display(args).run()
    except KeyboardInterrupt:
        print("\nOrbit preview interrupted. Nothing changed.")
        raise SystemExit(130)
    except BrokenPipeError:
        raise SystemExit(0)

if __name__=="__main__":main()
ORBIT_PYTHON
