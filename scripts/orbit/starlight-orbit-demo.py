#!/usr/bin/env python3
"""Starlight Engine Orbit // an offline, non-installing terminal preview."""
import argparse
import array
import hashlib
import io
import json
import locale
import math
import os
import random
import shutil
import subprocess
import sys
import time
import wave
from dataclasses import dataclass, field
from functools import lru_cache

STAGES = (
    ("PREFLIGHT", "Read local capabilities", "No packages, services, or settings changed."),
    ("RESOLVE", "Resolve the selected profile", "A sample manifest is resolved in memory."),
    ("TRANSFER", "Simulate model and runtime transfer", "Preview progress only. No network traffic."),
    ("VERIFY", "Check the sample payload with SHA-256", "Checks in-memory sample data, not a release."),
    ("LINK", "Preview component activation", "No files linked and no services started."),
    ("HANDOFF", "Build the preview receipt", "Starlight Engine has not been installed."),
)
PROFILES = {
    "balanced": ("Local model / Voice / Terminal", "Balanced desktop and hands-free preview"),
    "lite": ("Local model / Terminal", "Low-memory preview, voice omitted"),
    "studio": ("Local model / Voice / Terminal / Web", "Full cockpit and voice preview"),
}
VERSION = "2.9"
SCENARIOS = ("nominal", "offline", "checksum", "lost-ack")
EXPLORE = (
    ("guide", "Guided setup", "Pick a profile and review the simulated plan."),
    ("model", "Model reuse", "Verify a fixture or try the UI-only route."),
    ("offline", "Offline drill", "Resume from sample bytes already staged."),
    ("checksum", "Checksum drill", "Reject a bad sample and start a fresh transfer."),
    ("lost-ack", "Lost confirmation", "Check status without applying a second time."),
    ("sound", "Sound Lab", "Preview seven cues in two sound themes."),
)

DURATIONS = (1.8, 2.0, 4.8, 2.4, 2.3, 1.7)
SAMPLE_CHUNKS = 24
CHUNK_SIZE = 1024

def sample_payload(profile):
    """Known deterministic sample bytes, not an installable payload."""
    return b"".join(
        hashlib.sha256(f"orbit-preview:{profile}:{i}".encode()).digest() * 32
        for i in range(SAMPLE_CHUNKS)
    )

MODEL_CHOICES = (
    ("transfer", "NEW SAMPLE TRANSFER"),
    ("reuse", "EXISTING SAMPLE / VALID"),
    ("bad", "EXISTING SAMPLE / CORRUPT"),
    ("ui", "UI ONLY / NO MODEL"),
)


def inspect_model_sample(profile, choice):
    """Use a generated sample only; never enumerate or open model paths."""
    if choice not in ("reuse", "bad"):
        return None
    expected = sample_payload(profile)
    candidate = expected if choice == "reuse" else bytes((expected[0] ^ 1,)) + expected[1:]
    return hashlib.sha256(candidate).digest() == hashlib.sha256(expected).digest()


TARGETS = (
    "~/.local/share/starlight-engine/",
    "~/.config/starlight-engine/",
    "~/.local/bin/starlight",
)
# Cues are (start in seconds, MIDI note, note length, intensity).
CUES = {
    "start": ((0,48,.34,.70), (.085,55,.29,.50), (.18,62,.28,.68)),
    "stage": ((0,69,.14,.58), (.035,76,.12,.18)),
    "transfer": ((0,55,.16,.48), (.065,62,.14,.51), (.125,67,.16,.55)),
    "verify": ((0,64,.20,.52), (.10,71,.22,.48)),
    "hold": ((0,57,.18,.72), (.16,51,.30,.68)),
    "retry": ((0,52,.15,.55), (.08,57,.17,.61), (.15,64,.25,.59)),
    "done": ((0,48,.45,.69), (.10,55,.42,.52), (.20,60,.43,.58), (.30,64,.47,.66), (.41,72,.40,.44)),
    "abort": ((0,60,.13,.46), (.08,55,.17,.58), (.17,48,.31,.54)),
}
SOUND_THEMES = ("orbit", "soft")
AUDIO_RATE = 16000
DEFAULT_VOLUME = 55

def pcm_wav(samples):
    frames = samples[:]
    if sys.byteorder == "big":
        frames.byteswap()
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setparams((1, 2, AUDIO_RATE, 0, "NONE", "not compressed"))
        f.writeframes(frames.tobytes())
    return out.getvalue()

@lru_cache(maxsize=96)
def make_cue(label, theme="orbit", volume=DEFAULT_VOLUME):
    notes = CUES[label]
    rate = AUDIO_RATE
    last = max(start + duration for start, _, duration, _ in notes)
    tail = .14 if theme == "orbit" else .10
    buf = [0.] * int((last + tail) * rate)
    for start, midi, duration, gain in notes:
        hz = 440 * (2 ** ((midi - 69) / 12))
        # The soft bank rolls back upper partials and uses a gentler attack.
        attack = .013 if theme == "orbit" else .025
        for i in range(int(duration * rate)):
            t = i / rate
            envelope = min(1., t/attack, (duration-t)/.06)
            body = (math.sin(math.tau * hz * t) if theme == "soft" else
                    .78 * math.sin(math.tau * hz * t + .2 * math.sin(math.tau * hz * 2 * t)) +
                    .13 * math.sin(math.tau * hz * 3 * t))
            sample = gain * envelope * math.exp(-3.15*t) * body
            pos = int(start*rate) + i
            buf[pos] += sample
            echo = int((.089 if theme == "orbit" else .061) * rate)
            if pos + echo < len(buf):
                buf[pos+echo] += sample * (.17 if theme == "orbit" else .07)
    # Fixed headroom and a nonlinear slider keep warning cues gentle by default.
    scale = 13500 * (max(0, min(100, volume)) / 100) ** 1.25
    return pcm_wav(array.array("h", (round(scale * math.tanh(v)) for v in buf)))

SOUND_CUES = (
    ("start", "Launch"), ("transfer", "Transfer"), ("verify", "Verify"),
    ("hold", "Offline hold"), ("retry", "Retry"), ("done", "Complete"),
    ("abort", "Abort"),
)


def cue_peaks(label, theme, volume, count=24):
    """Peak envelope of the exact cue, not a microphone or speaker meter."""
    with wave.open(io.BytesIO(make_cue(label, theme, volume)), "rb") as reader:
        values = array.array("h")
        values.frombytes(reader.readframes(reader.getnframes()))
    if sys.byteorder == "big":
        values.byteswap()
    return tuple(max(map(abs, values[i*len(values)//count:(i+1)*len(values)//count]), default=0)
                 for i in range(count))


def audition(theme, volume):
    result = array.array("h")
    for label, _ in SOUND_CUES:
        with wave.open(io.BytesIO(make_cue(label,theme,volume)), "rb") as reader:
            clip = array.array("h")
            clip.frombytes(reader.readframes(reader.getnframes()))
            if sys.byteorder == "big":
                clip.byteswap()
        result.extend(clip)
        result.extend([0] * (AUDIO_RATE//5))
    return pcm_wav(result)

class Sound:
    def __init__(self, curses_api):
        self.c = curses_api
        self.player = None
        self.fallbacks = []
        if hasattr(os, "memfd_create") and os.path.isdir("/proc/self/fd"):
            for name, flags in (
                ("pw-play", ()), ("paplay", ()), ("aplay", ("-q",)),
                ("ffplay", ("-nodisp", "-autoexit", "-loglevel", "error")),
            ):
                program = shutil.which(name)
                if program:
                    self.fallbacks.append((program, *flags))
        self.advance_player()
        self.child = None

    def advance_player(self):
        self.player = self.fallbacks.pop(0) if self.fallbacks else None

    def stop(self):
        if self.child is not None:
            if self.child.poll() is None:
                self.child.terminate()
                try:
                    self.child.wait(timeout=.12)
                except subprocess.TimeoutExpired:
                    self.child.kill()
                    self.child.wait()
            self.child = None

    def reap_finished(self):
        if self.child is None:
            return False
        status = self.child.poll()
        if status is None:
            return True
        self.child = None
        if status:
            self.advance_player()
        return False

    def play(self, label, theme="orbit", volume=DEFAULT_VOLUME):
        if volume == 0:
            self.stop()
            return
        if self.child is not None and self.child.poll() not in (None, 0):
            self.advance_player()
        self.stop()
        if self.player:
            fd = None
            try:
                fd = os.memfd_create("orbit-cue", os.MFD_CLOEXEC)
                data = make_cue(label, theme, volume)
                if os.write(fd, data) != len(data):
                    raise OSError("short audio buffer")
                os.lseek(fd, 0, os.SEEK_SET)
                self.child = subprocess.Popen(
                    (*self.player, f"/proc/self/fd/{fd}"),
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, pass_fds=(fd,),
                )
                return
            except OSError:
                self.advance_player()
            finally:
                if fd is not None:
                    os.close(fd)
        try:
            self.c.beep()
        except self.c.error:
            pass


def readiness():
    total, _, free = shutil.disk_usage(os.getcwd())
    return {
        "python": ".".join(map(str, sys.version_info[:3])),
        "git": bool(shutil.which("git")),
        "curl": bool(shutil.which("curl")),
        "ffmpeg": bool(shutil.which("ffmpeg")),
        "gpu_tool": bool(shutil.which("nvidia-smi")),
        "free_gib": round(free / (1024**3), 1),
        "disk_gib": round(total / (1024**3), 1),
    }

@dataclass
class Orbit:
    profile: str
    scenario: str
    phase: str = "review"
    index: int = 0
    elapsed: float = 0.0
    rate: float = 1.0
    failure: str = ""
    recovered: bool = False
    attempts: int = 0
    retired: int = 0
    events: list = field(default_factory=list)
    staged: bytearray = field(default_factory=bytearray, repr=False)
    expected: str = ""
    observed: str = ""
    resumed_bytes: int = 0
    corrupt_bytes: int = 0
    cancelled_bytes: int = 0
    simulation_seconds: float = 0.0
    last_fault: str = ""
    model_source: str = "transfer"
    simulated_applies: int = 0
    status_checks: int = 0
    fixture_receipt: tuple = ()

    def result(self):
        outcome = {"done": "done", "cancelled": "cancelled", "review": "not_started", "unconfirmed": "unconfirmed"}.get(self.phase, "interrupted")
        return {
            "version": VERSION, "simulated": True, "installed": False, "network_used": False,
            "profile": self.profile, "scenario": self.scenario,
            "model_source": self.model_source,
            "model_transfer_simulated": self.model_source == "transfer" and self.index >= 2,
            "runtime_vram_measured": False,
            "simulated_apply_count": self.simulated_applies, "status_check_count": self.status_checks,
            "result_confirmed": self.phase == "done",
            "outcome": outcome, "last_stage": None if outcome == "not_started" else STAGES[self.index][0],
            "sample_bytes": len(self.staged), "sample_sha256": self.observed or None,
            "expected_sample_sha256": self.expected or None,
            "resumed_sample_bytes": self.resumed_bytes, "discarded_corrupt_sample_bytes": self.corrupt_bytes,
            "discarded_on_cancel_sample_bytes": self.cancelled_bytes, "retries": self.attempts,
            "first_failure": self.last_fault or None,
            "simulation_seconds": round(self.simulation_seconds, 2),
        }

    def stage_label(self, i):
        if (i == 2 and self.model_source != "transfer") or (i == 3 and self.model_source == "ui"):
            return "-", "SKIPPED", 6
        if self.phase == "review":
            return "·", "QUEUED", 6
        if self.phase == "cancelled":
            return ("+", "PREVIEWED", 3) if i < self.retired else ("-", "SKIPPED", 6)
        if self.phase == "unconfirmed" and i == self.index:
            return "!", "UNCONFIRMED", 4
        if self.phase == "done" or i < self.index:
            return "+", "PREVIEWED", 3
        if i > self.index:
            return "·", "QUEUED", 6
        if self.phase in ("hold", "paused", "rollback"):
            return "!", {"hold": "ON HOLD", "paused": "PAUSED", "rollback": "UNDOING"}[self.phase], 4
        return ">", "RECOVERING" if self.attempts and self.index in (2, 3) else "ACTIVE", 1

    def next_action(self):
        if self.phase == "unconfirmed":
            return "C check result  V plan  Q quit"
        if self.phase == "hold":
            return "R resume chunks  X cancel  L log" if self.index == 2 else "R re-transfer sample  X cancel  L log"
        if self.phase == "paused":
            return "Space resume  X cancel  L log"
        if self.phase == "rollback":
            return "Discarding staged sample only"
        if self.phase in ("done", "cancelled"):
            return "V receipt  Enter replay  G guide  Q quit"
        if self.phase == "run":
            return f"Space pause  X cancel  L log  F {self.rate:g}x"
        return f"G guide  V plan  Enter start  F {self.rate:g}x"


    @property
    def chunks(self):
        return len(self.staged) // CHUNK_SIZE

    def stage_sample(self, count):
        if count <= self.chunks:
            return
        batch = sample_payload(self.profile)[len(self.staged):count * CHUNK_SIZE]
        if self.scenario == "checksum" and not self.recovered and self.chunks == 0 and batch:
            batch = bytes((batch[0] ^ 1,)) + batch[1:]
        self.staged.extend(batch)


    def log(self, message):
        self.events.append(message)
        self.events[:] = self.events[-36:]

    def reset(self):
        self.phase, self.index, self.elapsed = "review", 0, 0.0
        self.failure, self.recovered = "", False
        self.attempts, self.retired = 0, 0
        self.staged.clear()
        self.expected = ("" if self.model_source == "ui" else
                         hashlib.sha256(sample_payload(self.profile)).hexdigest())
        self.observed = ""
        self.resumed_bytes = self.corrupt_bytes = self.cancelled_bytes = 0
        self.simulation_seconds, self.last_fault = 0.0, ""
        self.events.clear()
        self.simulated_applies = self.status_checks = 0
        self.fixture_receipt = ()

    def start(self):
        if self.phase == "unconfirmed":
            return False
        if self.model_source not in ("transfer", "reuse", "ui"):
            raise ValueError("Blocked source: choose a verified sample or UI only.")
        self.reset()
        self.phase = "run"
        self.log("SIMULATION started / " + self.profile)
        self.log("Stage 01 / " + STAGES[0][0])
        return True

    def abandon(self):
        if self.phase not in ("run", "paused", "hold"):
            return False
        self.phase, self.elapsed = "rollback", 0.0
        self.log("Simulating discard of the in-memory staging plan")
        return True

    def tick(self, dt):
        if self.phase in ("run", "rollback"):
            self.simulation_seconds += dt * self.rate
        if self.phase == "rollback":
            self.elapsed += dt * self.rate
            if self.elapsed >= 1.2:
                self.phase, self.elapsed, self.retired = "cancelled", 0.0, self.index
                self.cancelled_bytes = len(self.staged)
                self.staged.clear()
                self.log("Preview cancelled / no files to restore")
                return True
            return False
        if self.phase != "run":
            return False
        self.elapsed += dt * self.rate
        duration = DURATIONS[self.index]
        if self.index == 2:
            stop_for_demo = self.scenario == "offline" and not self.recovered
            if stop_for_demo and self.elapsed >= duration * .54:
                self.elapsed = duration * .54
                self.stage_sample(int(SAMPLE_CHUNKS * .54))
                self.phase, self.failure = "hold", "SIMULATED link unavailable"
                self.last_fault = self.failure
                self.log(f"Link paused / preserved {self.chunks} sample chunks")
                return True
            self.stage_sample(min(SAMPLE_CHUNKS, int(SAMPLE_CHUNKS * self.elapsed / duration)))
        if self.index == 3 and self.elapsed >= duration * .54 and not self.observed:
            self.observed = hashlib.sha256(self.staged).hexdigest()
            if self.observed != self.expected:
                self.phase, self.failure = "hold", "SAMPLE checksum mismatch"
                self.last_fault = self.failure
                self.log("Sample SHA-256 mismatch; halted before activation")
                return True
            self.log("Sample SHA-256 matches (no release verified)")
        if self.elapsed >= duration:
            self.log("Preview complete / " + STAGES[self.index][0])
            if self.index == 1 and self.model_source in ("reuse", "ui"):
                self.elapsed -= duration
                if self.model_source == "reuse":
                    self.staged.extend(sample_payload(self.profile))
                    self.index = 3
                    self.log("Existing sample staged in memory / transfer skipped")
                else:
                    self.index = 4
                    self.log("UI only / sample transfer and verification skipped")
                return True
            self.elapsed -= duration
            if self.index == 4:
                self.simulated_applies += 1
                self.fixture_receipt = (self.profile, self.scenario, self.model_source, self.simulated_applies)
                self.log("Fixture apply recorded once / no system changes")
            if self.index == len(STAGES) - 1:
                if self.scenario == "lost-ack":
                    self.phase = "unconfirmed"
                    self.last_fault = "SIMULATED acknowledgement lost"
                    self.log("Acknowledgement missing / result not confirmed")
                else:
                    self.phase = "done"
                    self.log("Receipt sealed / no system changes")
            else:
                self.index += 1
                self.log(f"Stage {self.index + 1:02} / " + STAGES[self.index][0])
            return True
        return False

    def check_result(self):
        """Consult the read-only in-memory status fixture, never replay apply."""
        if self.phase != "unconfirmed":
            return False
        self.status_checks += 1
        if self.fixture_receipt != (self.profile, self.scenario, self.model_source, 1):
            self.log("Status read did not confirm this plan")
            return False
        self.phase = "done"
        self.log("Read-only status confirmed the original simulated apply")
        return True

    def retry(self):
        if self.phase != "hold":
            return False
        self.recovered, self.phase = True, "run"
        self.attempts += 1
        if self.index == 3:
            self.corrupt_bytes = len(self.staged)
            self.staged.clear()
            self.observed = ""
            self.index, self.elapsed = 2, 0.0
            self.log("Discarded corrupt sample; re-transferring from chunk 1")
        else:
            self.resumed_bytes = len(self.staged)
            self.log(f"Resumed after {self.chunks} staged sample chunks")
        return True

    @property
    def progress(self):
        if self.phase == "done":
            return 1.0
        if self.phase == "unconfirmed":
            return .99
        if self.phase == "cancelled":
            return 0.0
        if self.phase == "rollback":
            return sum(DURATIONS[:self.index]) / sum(DURATIONS) * max(0, 1 - self.elapsed / 1.2)
        return min(1.0, (sum(DURATIONS[:self.index]) + min(self.elapsed, DURATIONS[self.index])) / sum(DURATIONS))

def receipt(profile, scenario):
    return {
        "name": "Starlight Orbit", "version": VERSION, "mode": "preview", "profile": profile,
        "scenario": scenario, "network_used": False, "installed": False,
        "components": PROFILES[profile][0].split(" / "),
        "stages": [stage[0] for stage in STAGES],
        "example_destinations": list(TARGETS),
        "sample_payload_bytes": SAMPLE_CHUNKS * CHUNK_SIZE,
        "local_readiness": readiness(),
    }

def verify_demo(profile, scenario):
    """Exercise the exact interactive state engine without a terminal or sleeps."""
    state = Orbit(profile, scenario)
    state.start()
    first_failure = ""
    for _ in range(1000):
        state.tick(.06)
        if state.phase == "hold":
            if state.attempts:
                break
            first_failure = state.failure
            state.retry()
        if state.phase == "unconfirmed":
            first_failure = state.last_fault
            if not state.check_result():
                break
        if state.phase == "done":
            break
    ok = (
        state.phase == "done" and state.expected == state.observed
        and len(state.staged) == SAMPLE_CHUNKS * CHUNK_SIZE
        and state.attempts == int(scenario in ("offline", "checksum"))
        and state.simulated_applies == 1
        and state.status_checks == int(scenario == "lost-ack")
    )
    result = state.result()
    result.update(passed=ok, first_failure=first_failure or None)
    return result


def plain(profile, scenario):
    result = receipt(profile, scenario)
    print("STARLIGHT ENGINE / ORBIT  |  OFFLINE INSTALLATION PREVIEW")
    print("Profile:", profile, "//", PROFILES[profile][0])
    print("Scenario:", scenario)
    for i, entry in enumerate(STAGES, 1):
        print(f"{i:02} {entry[0]:10} {entry[1]}")
        if (scenario, i) == ("offline", 3):
            print("   Recovery sample: resume existing in-memory chunks.")
        if (scenario, i) == ("checksum", 4):
            print("   Recovery sample: discard corrupt chunks and re-transfer.")
        if (scenario, i) == ("lost-ack", 6):
            print("   Confirmation drill: read status without applying again.")
    d = result["local_readiness"]
    print(f"Local checks: Python {d['python']} | {d['free_gib']:.1f} GiB free | "
          f"git {'found' if d['git'] else 'not found'} | curl {'found' if d['curl'] else 'not found'}")
    print("No network used. Nothing downloaded or installed.")

def dashboard(screen, args, c, audio):
    phase = Orbit(args.profile, args.scenario)
    d = readiness()
    timeout_ms = None
    try:
        c.curs_set(0)
    except c.error:
        pass
    color = c.has_colors() and not (args.no_color or os.getenv("NO_COLOR"))
    if color:
        try:
            c.use_default_colors()
            bg = -1
        except c.error:
            bg = c.COLOR_BLACK
        palette = ((51, 141, 84, 221, 69, 253) if c.COLORS >= 256 else
                   (c.COLOR_CYAN, c.COLOR_MAGENTA, c.COLOR_GREEN,
                    c.COLOR_YELLOW, c.COLOR_BLUE, c.COLOR_WHITE))
        try:
            for i, fg in enumerate(palette, 1):
                c.init_pair(i, fg, bg)
        except c.error:
            color = False
    ascii_only = args.ascii or "UTF" not in (locale.getpreferredencoding(False).upper())
    rng = random.Random(5117)
    stars = [(rng.random(), rng.random(), rng.random()) for _ in range(54)]
    last = time.monotonic()
    motion, sound = not args.reduced_motion, args.sound
    panel = "explore" if args.explore else "guide" if args.guided else ""
    explore_index, explore_origin, explore_child = 0, "", False
    theme, volume = args.sound_theme, args.volume
    guide_cursor = 0
    cue_index, lab_notice = 0, ""
    model_cursor, model_check = 0, None
    peak_key, peaks = None, ()
    guide = [args.profile, args.scenario]
    guide_fields = ("profile", "scenario", "review")
    guide_values = (tuple(PROFILES), SCENARIOS)

    view_at = 0.0
    speed, aspect, old_speed, old_aspect = 1.0, .49, 1.0, .49
    signature = None
    scroll = 0
    frame_cache = {}
    frame = {}

    def style(p=0, flag=0):
        return (c.color_pair(p) if p and color else 0) | flag

    def put(y, x, value, attr=0):
        if not (0 <= y < h and x < w - 1):
            return
        if x < 0:
            value, x = value[-x:], 0
        for i, ch in enumerate(value[:w - x - 1], x):
            frame[(y, i)] = (ch, attr)

    def emit_frame():
        # Update only changed cells, grouped by contiguous attribute.
        changes = {pos: frame.get(pos, (" ", 0)) for pos in frame.keys() | frame_cache.keys()
                   if frame.get(pos, (" ", 0)) != frame_cache.get(pos, (" ", 0))}
        groups = []
        for (y, x), (ch, attr) in sorted(changes.items()):
            if groups and groups[-1][0] == y and groups[-1][1] + len(groups[-1][2]) == x and groups[-1][3] == attr:
                groups[-1][2] += ch
            else:
                groups.append([y, x, ch, attr])
        for y, x, s, attr in groups:
            try:
                screen.addstr(y, x, s, attr)
            except c.error:
                pass
        frame_cache.clear()
        frame_cache.update(frame)
        screen.refresh()

    def centered(y, value, attr=0, x=0, span=None):
        span = w if span is None else span
        put(y, x + max(0, (span - len(value)) // 2), value[:max(0, span - 1)], attr)

    def rings(y, x, hh, ww, t, shear):
        if hh < 5 or ww < 18:
            return
        cx, cy = x + ww // 2, y + hh // 2
        for sx, sy, glow in stars:
            a, b = x + int(sx * (ww - 1)), y + int(sy * (hh - 1))
            char = "." if glow < .85 or math.sin(t * 1.7 + glow * 39) < 0.45 else "+"
            put(b, a, char, style(5, c.A_DIM))
        radius = min(ww * .229, (hh - 2) * .94)
        primary = {"hold": 4, "done": 3, "rollback": 4, "cancelled": 5}.get(phase.phase, 1)
        for i, (size, speed, ink) in enumerate(((1., .56, primary), (.78, -.88, 2), (.51, 1.18, 5))):
            for j in range(180):
                theta = (j / 180) * math.tau
                beam = (theta * (2 + i) + t * speed + i) % math.tau
                if beam > 4.6:
                    continue
                xx = cx + round(radius * size * math.cos(theta))
                yy = cy + round(min(radius * shear, (hh - 2) / 2) * size * math.sin(theta - i * .09))
                glyph = ("." if ascii_only else "·") if beam > 2.4 else (
                    "+" if ascii_only else ("◆" if beam < .28 else "•"))
                put(yy, xx, glyph, style(ink, c.A_BOLD if beam < 1.3 else c.A_NORMAL))
        core = {"review": "ARM", "run": "LIVE", "paused": "PAUSE", "hold": "HOLD", "done": "OK",
                "rollback": "UNDO", "cancelled": "OFF", "unconfirmed": "WAIT"}[phase.phase]
        centered(cy, f" {core} ", style(4 if phase.phase in ("hold", "unconfirmed") else 1, c.A_BOLD), x, ww)

    def compact_core(y, x, t):
        # A three-row orb for 48-column desktops. Never covers controls.
        for i in range(40):
            rad = math.tau * i / 40
            sx = x + round(7 * math.cos(rad))
            sy = y + round(1.0 * math.sin(rad))
            light = (rad - t * 2.7) % math.tau < 1.6
            if ascii_only:
                mark = "*" if light else "."
            else:
                mark = "◆" if light else "·"
            put(sy, sx, mark, style(4 if phase.phase == "hold" else 1 if light else 5))
        short = {"review":"ARM","run":"LIVE","paused":"PAUSE","hold":"HOLD",
                 "rollback":"UNDO","done":"OK","cancelled":"OFF","unconfirmed":"WAIT"}[phase.phase]
        put(y, x-len(short)//2, short, style(1,c.A_BOLD))

    def cue(label):
        if sound:
            audio.play(label, theme, volume)

    last_marker, marked_at = None, last
    while True:
        now = time.monotonic()
        delta = min(now - last, .18)
        last = now
        h, w = screen.getmaxyx()
        if not panel and h >= 15 and w >= 48 and phase.tick(delta):
            cue({"done": "done", "hold": "hold", "unconfirmed": "hold", "cancelled": "abort"}.get(phase.phase,
                {2:"transfer",3:"verify"}.get(phase.index,"stage")))
        roomy = h >= 21 and w >= 68
        visible = h >= 15 and w >= 48 and not panel
        marker = (phase.phase, panel, motion, h, w, phase.profile, phase.scenario)
        if marker != last_marker:
            last_marker, marked_at = marker, now
        running = visible and phase.phase in ("run", "rollback")
        ring_visible = visible and (roomy or h >= 18)
        animated = (motion and ring_visible and phase.phase not in ("paused", "cancelled")
                    and (running or now-marked_at < 2.8))
        if animated:
            speed, aspect = ((1.24, .34), (.9, .75), (1.6, .49), (.72, .69), (.96, .57), (.53, .73))[phase.index]
            speed = {"hold": .19, "done": .38, "rollback": -.7}.get(phase.phase, speed)
            eased = 1 - math.exp(-delta * 5)
            old_speed += (speed - old_speed) * eased
            old_aspect += (aspect - old_aspect) * eased
            view_at += delta * old_speed
        audio_active = audio.reap_finished()
        key_frame = (h, w, phase.phase, phase.index, int(phase.progress * 500), phase.profile,
                     phase.scenario, phase.rate, panel, scroll, sound, motion, len(phase.events),
                     guide_cursor, tuple(guide), phase.observed, phase.chunks, theme, volume,
                     cue_index, lab_notice, model_cursor, model_check, phase.model_source, explore_index, (audio_active if panel == "sound" else False))
        repaint = key_frame != signature or animated
        signature = key_frame
        wait_ms = (55 if animated and running and roomy else 105 if animated else
                   130 if running else 150 if audio_active else -1)
        if repaint:
            frame.clear()
            if h < 15 or w < 48:
                put(0, 1, "ORBIT / Resize to at least 48 x 15.", style(4, c.A_BOLD))
                put(2, 1, "Preview paused. Q to quit.")
            else:
                put(0, 0, " " * (w - 1), style(1, c.A_REVERSE))
                put(0, 2, "STARLIGHT ENGINE  /  O R B I T", style(1, c.A_REVERSE | c.A_BOLD))
                if w >= 65:
                    put(0, w - 25, "OFFLINE  //  SIMULATION", style(1, c.A_REVERSE))
                put(2, 2, f"PROFILE {phase.profile.upper()}   /   SCENARIO {phase.scenario.upper()}",
                    style(1, c.A_BOLD))
                put(3, 2, "PREVIEW ONLY  /  no downloads, no system changes", style(4))
                audio_status = f"ON | {theme.upper()} {volume}%" if sound and volume else "MUTED"
                put(4, 2, f"AUDIO {audio_status}  /  B mute  U lab", style(5))
                if panel == "explore":
                    put(5, 2, "EXPLORE ORBIT  /  SIMULATION ONLY", style(2, c.A_BOLD))
                    for i, (_, name, description) in enumerate(EXPLORE):
                        put(6+i, 2, ("> " if explore_index == i else "  ") + name, style(
                            1 if explore_index == i else 6, c.A_BOLD if explore_index == i else 0))
                        if w >= 80:
                            put(6+i, 26, description, style(5 if explore_index == i else 6))
                    if 18 <= h and w < 80:
                        put(13, 2, EXPLORE[explore_index][2], style(5))
                elif panel == "guide":
                    put(5, 2, "FLIGHT PLAN  /  GUIDED SETUP", style(2, c.A_BOLD))
                    rows = (f"PROFILE     < {guide[0].upper()} >",
                            f"SCENARIO    < {guide[1].upper()} >",
                            "[ REVIEW THIS PLAN ]")
                    for i, label in enumerate(rows):
                        put(7 + i, 2, ("> " if i == guide_cursor else "  ") + label,
                            style(1 if i == guide_cursor else 6, c.A_BOLD if i == guide_cursor else 0))
                    if h >= 19:
                        put(11, 2, "Y  Rehearse a model source first", style(5))
                        put(12, 2, PROFILES[guide[0]][0], style(6))
                        put(13, 2, {"nominal": "Clean flight. All preview stages complete.",
                                    "offline": "Pause transfer and resume existing chunks.",
                                    "checksum": "Reject corrupt bytes and start a clean transfer.",
                                    "lost-ack": "Check status instead of applying twice."}[guide[1]], style(6))
                elif panel == "model":
                    choice, _ = MODEL_CHOICES[model_cursor]
                    put(5, 2, "MODEL PREFLIGHT  /  IN-MEMORY FIXTURES", style(2, c.A_BOLD))
                    for i, (_, label) in enumerate(MODEL_CHOICES):
                        put(6+i, 2, ("> " if model_cursor == i else "  ") + label,
                            style(1 if model_cursor == i else 6, c.A_BOLD if model_cursor == i else 0))
                    if model_check is False:
                        put(10, 2, "HASH MISMATCH / reuse blocked", style(4, c.A_BOLD))
                        put(11, 2, "Choose UI ONLY to continue without the model.", style(6))
                    elif model_check is True:
                        put(10, 2, "HASH MATCH / use existing sample", style(3, c.A_BOLD))
                        put(11, 2, "Enter again to review the no-transfer plan.", style(6))
                    else:
                        put(10, 2, "Fixture bytes: " + ("0 (UI only)" if choice == "ui" else "24 KiB (not model weights)"), style(5))
                        put(11, 2, "Runtime VRAM: not measured", style(6))
                    if h >= 18:
                        put(12, 2, "No user files, models, or GPU accessed.", style(6))
                elif panel == "sound":
                    label, name = SOUND_CUES[cue_index]
                    put(5, 2, "SOUND LAB  /  SYNTH CUE BANK", style(2, c.A_BOLD))
                    put(7, 2, f"< {name.upper()} >   CUE {cue_index+1:02}/{len(SOUND_CUES)}", style(1, c.A_BOLD))
                    display = "PLAYER ACTIVE" if audio_active else (
                        (lab_notice or "READY") if sound and volume else "MUTED")
                    put(8, 2, f"{theme.upper()} / {volume}%   |   {display}", style(3 if audio_active else 6))
                    key = (label, theme, volume)
                    if peak_key != key:
                        peaks = cue_peaks(*key)
                        peak_key = key
                    bars = " .:-=+*#%@" if ascii_only else " ▁▂▃▄▅▆▇██"
                    envelope = "".join(bars[min(9, (p * 10) // 13500)] for p in peaks)
                    put(10, 2, "SIGNAL [" + envelope + "]", style(1))
                    if h >= 19:
                        put(12, 2, "Generated waveform preview, not speaker output.", style(6))
                        put(13, 2, "ENTER previews one cue. It never starts setup.", style(6))
                        if phase.phase in ("run", "rollback"):
                            put(14, 2, "Simulation waits while the Sound Lab is open.", style(4))
                elif panel:
                    rows = {
                        "help": ["CONTROL DECK", "Enter    Start / replay the simulation",
                                 "P        Cycle performance profiles", "S        Cycle simulated fault scenarios",
                                 "E        Explore setup, recovery and the Sound Lab",
                                 "R        Retry a halted stage", "C        Check an unconfirmed result without retrying", "L / I    Event log / local readiness",
                                 "Space    Pause/resume   F   Toggle demo speed",
                                 "M        Motion toggle  B   Mute/unmute",
                                 "T        Change sound theme  [ ]   Volume",
                                 "A        Audition the selected sound theme",
                                 "U        Sound Lab: preview an individual cue",
                                 "Y        Rehearse a model source or UI-only plan",
                                 "V        Review plan or result receipt",
                                 "X        Cancel and preview rollback",
                                 "G        Guided setup (arrow keys / Tab)",
                                 "? / Esc  Help / close panel  Q   Quit"],
                        "log": ["FLIGHT RECORDER  /  IN MEMORY ONLY", *phase.events],
                        "info": ["LOCAL READINESS  /  READ ONLY",
                                 f"Python {d['python']}   |   Storage {d['free_gib']:.1f} GiB free",
                                 *(f"{k:10} {'found on PATH' if d[k] else 'not found on PATH'}" for k in ("git", "curl", "ffmpeg")),
                                 f"NVIDIA tool: {'found' if d['gpu_tool'] else 'not found'} (not a GPU check)",
                                 "These observations do not certify install readiness."],
                        "plan": [("MISSION RECEIPT" if phase.phase in ("done", "cancelled") else "INSTALL PLAN")
                                 + "  /  PREVIEW ONLY",
                                 f"Profile: {phase.profile.upper()} ({PROFILES[phase.profile][1]})",
                                 f"Components: {PROFILES[phase.profile][0] if phase.model_source != 'ui' else 'Terminal UI only'}",
                                 *([("Existing sample: transfer skipped; SHA-256 still checked."
                                      if phase.model_source == "reuse" else
                                      "UI ONLY: model transfer and verification skipped."),
                                    "Fixture bytes: " + ("24 KiB" if phase.model_source == "reuse" else "0"),
                                    "Runtime VRAM: not measured"] if phase.model_source != "transfer" else []),
                                 "Example paths only (not detected or written):",
                                 *TARGETS,
                                 f"Outcome: {phase.phase.upper()}  /  Retries: {phase.attempts}",
                                 *([f"Simulated applies: {phase.simulated_applies} | Status reads: {phase.status_checks}",
                                    "Confirmed by a read-only sample status check." if phase.phase == "done" else
                                    "Result not confirmed. No second apply."] if phase.scenario == "lost-ack" else []),
                                 *(["Recovered sample bytes",
                                    f"Resumed: {phase.resumed_bytes:,}  |  Corrupt discarded: {phase.corrupt_bytes:,}"] if phase.attempts else []),
                                 *([f"Discarded during cancel: {phase.cancelled_bytes:,} bytes"] if phase.phase == "cancelled" else []),
                                 *(["Sample SHA-256: " + ("MATCH" if phase.observed == phase.expected else "MISMATCH"),
                                    "Expected prefix: " + phase.expected[:16],
                                    "Observed prefix: " + phase.observed[:16]] if phase.observed else []),
                                 f"Completed sample stages before cancel: {phase.retired}" if phase.phase == "cancelled"
                                 else "No package upgrades, services or PATH changes.",
                                 "Network used: NO   Packages installed: NO"],
                        "cancel": ["ABORT DEMO?", "No real work will be undone.",
                                   "Enter    Simulate discarding staging data",
                                   "Esc      Keep the current run"],
                    }[panel]
                    put(5, 2, rows[0], style(2, c.A_BOLD))
                    space = max(1, h - 10)
                    limit = max(0, len(rows) - 1 - space)
                    scroll = max(0, min(scroll, limit))
                    for i, row in enumerate(rows[1 + scroll:1 + scroll + space], 7):
                        put(i, 3, row, style(6))
                else:
                    deck = h >= 21 and w >= 68
                    if deck:
                        split = max(30, int(w * .48))
                        rings(5, 2, h - 13, split - 4, view_at, old_aspect)
                        put(5, split, "MISSION TIMELINE", style(5, c.A_BOLD))
                        for i, entry in enumerate(STAGES):
                            glyph, status, ink = phase.stage_label(i)
                            if ascii_only and glyph == "·":
                                glyph = "."
                            y = 6 + i * (2 if h >= 25 else 1)
                            put(y, split, f"{glyph} {i+1:02}  {entry[0]:10}  {status}",
                                style(ink, c.A_BOLD if ink in (1, 4) else c.A_NORMAL))
                    else:
                        names = ("PRE", "RES", "XFER", "HASH", "LINK", "END")
                        for i, short in enumerate(names):
                            glyph, _, ink = phase.stage_label(i)
                            if ascii_only and glyph == "·":
                                glyph = "."
                            put(5, 2+i*7, f"{glyph}{short}", style(ink, c.A_BOLD if ink in (1,4) else 0))
                        if phase.phase in ("run", "paused", "hold", "rollback", "unconfirmed"):
                            _, status, ink = phase.stage_label(phase.index)
                            put(6, 2, f"STAGE {phase.index+1}/6  {STAGES[phase.index][0]}  /  {status}", style(ink))
                        if h >= 18:
                            compact_core(8, w // 2, view_at)
                    if deck and h >= 29:
                        tline = 6 + len(STAGES) * 2
                        put(tline, split, {"reuse": "EXISTING SAMPLE", "ui": "NO MODEL SAMPLE"}.get(phase.model_source, "SAMPLE TRANSFER"), style(5, c.A_BOLD))
                        put(tline + 1, split, ("UI only" if phase.model_source == "ui" else f"{phase.chunks:02}/{SAMPLE_CHUNKS} KiB in memory"), style(1))
                        check = "N/A" if phase.model_source == "ui" else "PENDING" if not phase.observed else "MATCH" if phase.expected == phase.observed else "MISMATCH"
                        put(tline + 2, split, f"SHA-256 {check}  /  retry {phase.attempts}", style(3 if check == "MATCH" else 4 if check == "MISMATCH" else 6))
                    if phase.phase == "hold":
                        msg = phase.failure + "  |  R to retry."
                    elif phase.phase == "unconfirmed":
                        msg = "Result not confirmed  |  C check status"
                    elif phase.phase == "done":
                        msg = "SIMULATION COMPLETE  /  Nothing was installed."
                    elif phase.phase == "rollback":
                        msg = "ROLLBACK PREVIEW  /  Discarding sample staging"
                    elif phase.phase == "cancelled":
                        msg = "DEMO CANCELLED  /  Nothing to restore."
                    elif phase.phase == "review":
                        msg = "ENTER to launch preview  /  P profile  S scenario"
                    else:
                        msg = STAGES[phase.index][1] if phase.phase == "run" else "PAUSED  /  Space to continue"
                    put(h - 7, 2, msg, style(4 if phase.phase in ("hold", "unconfirmed") else 1, c.A_BOLD))
                    if h >= 19:
                        detail = PROFILES[phase.profile][0] if phase.phase == "review" else STAGES[phase.index][2]
                        if phase.scenario == "lost-ack" and phase.phase in ("unconfirmed", "done"):
                            detail = f"Simulated applies: {phase.simulated_applies}   Status reads: {phase.status_checks}"
                        if phase.index == 2 and phase.phase in ("run", "paused"):
                            detail = f"SAMPLE TRANSFER   {phase.chunks:02}/{SAMPLE_CHUNKS} chunks   /   memory only"
                        put(h - 6, 2, detail, style(6))
                    fill = max(1, w - 14)
                    n = min(fill, int(fill * phase.progress))
                    put(h - 4, 2, "[" + ("#" if ascii_only else "━") * n, style(3, c.A_BOLD))
                    put(h - 4, 3 + n, ("." if ascii_only else "─") * (fill - n) +
                        f"] {phase.progress:>4.0%}", style(1))
                footer = ("Arrows choose  Enter open  Esc back" if panel == "explore" else
                          "Arrows/Tab choose  Enter select  E explore" if panel == "guide" else
                          "Enter start  Esc back  Arrows scroll" if panel == "plan" and phase.phase == "review" else
                          "Arrows choose  Enter check/review  Esc back" if panel == "model" else
                          "< > cue  Enter play  T theme  [ ] vol  B mute" if panel == "sound" else
                          "Arrows scroll  Esc close  Q quit" if panel else
                          ("E explore  " if phase.phase in ("review", "done", "cancelled") else "") +
                          phase.next_action() + (("  Y models" if phase.phase in ("review", "done", "cancelled") else "  ? help") if w >= 75 else ""))
                put(h - 2, 2, footer, style(1))
            emit_frame()
        if timeout_ms != wait_ms:
            timeout_ms = wait_ms
            screen.timeout(wait_ms)
        key = screen.getch()
        if wait_ms < 0:
            last = time.monotonic()

        if key in (ord("q"), ord("Q"), 3):
            return phase.result()
        if key == c.KEY_RESIZE:
            screen.erase()
            frame_cache.clear()
            signature = None
            continue
        if key < 0:
            continue
        if h >= 15 and w >= 48 and panel == "explore":
            if key in (27, ord("e"), ord("E")):
                panel = explore_origin
            elif key in (c.KEY_UP, c.KEY_LEFT, c.KEY_BTAB, c.KEY_DOWN, c.KEY_RIGHT, 9):
                step = -1 if key in (c.KEY_UP, c.KEY_LEFT, c.KEY_BTAB) else 1
                explore_index = (explore_index + step) % len(EXPLORE)
            elif key in (10, 13, c.KEY_ENTER):
                target = EXPLORE[explore_index][0]
                explore_child = True
                if target == "guide":
                    panel, guide_cursor, guide = "guide", 0, [phase.profile, phase.scenario]
                elif target == "model":
                    panel, model_check = "model", None
                    model_cursor = next(i for i, (source, _) in enumerate(MODEL_CHOICES) if source == phase.model_source)
                elif target == "sound":
                    audio.stop()
                    panel, lab_notice = "sound", ""
                else:
                    phase.model_source, phase.scenario = "transfer", target
                    phase.reset()
                    panel, scroll = "plan", 0
        elif panel == "explore":
            if key in (27, ord("e"), ord("E")):
                panel = explore_origin
        elif explore_child and key == 27 and panel in ("guide", "model", "sound", "plan"):
            if panel == "sound":
                audio.stop()
            panel, explore_child = "explore", False
        elif key in (ord("e"), ord("E")) and phase.phase in ("review", "done", "cancelled") and panel in ("", "guide", "plan") and h >= 15 and w >= 48:
            if not explore_child:
                explore_origin = panel
            panel, explore_child = "explore", False
        elif panel == "sound" and key in (27, ord("u"), ord("U")):
            audio.stop()
            panel, lab_notice = "", ""
        elif key == 27:
            panel = ""
        elif panel == "model":
            if key in (ord("y"), ord("Y")):
                panel = ""
            elif key in (c.KEY_LEFT, c.KEY_RIGHT, c.KEY_UP, c.KEY_DOWN):
                step = -1 if key in (c.KEY_LEFT, c.KEY_UP) else 1
                model_cursor, model_check = (model_cursor + step) % len(MODEL_CHOICES), None
            elif key in (10, 13, c.KEY_ENTER):
                choice, _ = MODEL_CHOICES[model_cursor]
                if choice in ("reuse", "bad") and model_check is not True:
                    model_check = inspect_model_sample(phase.profile, choice)
                    cue("verify" if model_check else "hold")
                else:
                    phase.model_source = choice
                    # A no-transfer rehearsal is independent of transfer fault scenarios.
                    if choice != "transfer":
                        phase.scenario = "nominal"
                    phase.reset()
                    panel, scroll = "plan", 0
        elif key in (ord("y"), ord("Y")) and phase.phase in ("review", "done", "cancelled") and panel in ("", "guide", "plan"):
            model_cursor = next(i for i, (source, _) in enumerate(MODEL_CHOICES) if source == phase.model_source)
            panel, model_check = "model", None
        elif panel == "sound" and key in (c.KEY_LEFT, c.KEY_RIGHT, c.KEY_UP, c.KEY_DOWN):
            audio.stop()
            step = -1 if key in (c.KEY_LEFT, c.KEY_UP) else 1
            cue_index, lab_notice = (cue_index + step) % len(SOUND_CUES), ""
        elif panel == "sound" and key in (10, 13, c.KEY_ENTER, ord("a"), ord("A")):
            if sound and volume:
                cue(SOUND_CUES[cue_index][0])
                lab_notice = "CUE SENT"
        elif key in (ord("u"), ord("U")) and phase.phase != "unconfirmed" and panel not in ("guide", "cancel") and h >= 15 and w >= 48:
            audio.stop()
            panel, lab_notice = "sound", ""
        elif panel == "sound" and key not in map(ord, "tT[]bBmM"):
            continue
        elif panel == "guide":
            if key in (c.KEY_UP, c.KEY_BTAB):
                guide_cursor = (guide_cursor - 1) % len(guide_fields)
            elif key in (c.KEY_DOWN, 9):
                guide_cursor = (guide_cursor + 1) % len(guide_fields)
            elif key in (c.KEY_LEFT, c.KEY_RIGHT) and guide_cursor < 2:
                values = guide_values[guide_cursor]
                offset = 1 if key == c.KEY_RIGHT else -1
                guide[guide_cursor] = values[(values.index(guide[guide_cursor]) + offset) % len(values)]
            elif key in (10, 13, c.KEY_ENTER):
                if guide_cursor < 2:
                    guide_cursor += 1
                else:
                    phase.profile, phase.scenario = guide
                    phase.model_source = "transfer"
                    phase.reset()
                    panel, scroll = "plan", 0
        elif panel == "plan" and phase.phase == "review" and key in (10, 13, c.KEY_ENTER):
            panel, explore_child = "", False
            phase.start()
            cue("start")
        elif panel == "cancel" and key in (10, 13, c.KEY_ENTER):
            panel = ""
            phase.abandon()
        elif panel == "cancel":
            continue
        elif key in (ord("?"), ord("l"), ord("L"), ord("i"), ord("I"), ord("v"), ord("V")):
            target = {"?": "help", "l": "log", "i": "info", "v": "plan"}[chr(key).lower()]
            panel = "" if panel == target else target
            scroll = 999 if panel == "log" else 0
        elif panel and key in (c.KEY_UP, c.KEY_DOWN, c.KEY_PPAGE, c.KEY_NPAGE):
            scroll += {c.KEY_UP: -1, c.KEY_DOWN: 1, c.KEY_PPAGE: -5, c.KEY_NPAGE: 5}[key]
        elif key in (ord("m"), ord("M")):
            motion = not motion

        elif key in (ord("t"), ord("T")):
            theme = SOUND_THEMES[(SOUND_THEMES.index(theme)+1) % len(SOUND_THEMES)]
            phase.log(f"Sound theme {theme}")
            if panel == "sound":
                audio.stop()
                lab_notice = ""
            else:
                cue("verify")
        elif key in (ord("["), ord("]")):
            adjusted = min(100, max(0, volume + (5 if key == ord("]") else -5)))
            if adjusted != volume:
                volume = adjusted
                if panel == "sound":
                    audio.stop()
                    lab_notice = ""
                phase.log(f"Sound volume {volume}%")
            if volume == 0:
                audio.stop()
        elif key in (ord("a"), ord("A")):
            if phase.phase != "unconfirmed":
                cue("done")
        elif key in (ord("b"), ord("B")):
            sound = not sound
            lab_notice = ""
            phase.log("Sound cues " + ("on" if sound else "off"))
            if not sound:
                audio.stop()
        elif not panel and h >= 15 and w >= 48:
            if key in (10, 13, c.KEY_ENTER) and phase.phase in ("review", "done", "cancelled"):
                phase.start()
                cue("start")
            elif key in (ord("p"), ord("P"), ord("s"), ord("S")) and phase.phase in ("review", "done", "cancelled"):
                key_p = chr(key).lower() == "p"
                field_name = "profile" if key_p else "scenario"
                sequence = tuple(PROFILES) if key_p else SCENARIOS
                setattr(phase, field_name, sequence[(sequence.index(getattr(phase, field_name)) + 1) % len(sequence)])
                phase.model_source = "transfer"
                phase.reset()
            elif key in (ord("c"), ord("C")) and phase.phase == "unconfirmed":
                if phase.check_result():
                    cue("done")
            elif key in (ord("r"), ord("R")):
                if phase.retry():
                    cue("retry")
            elif key in (ord("g"), ord("G")) and phase.phase in ("review", "done", "cancelled"):
                panel, guide_cursor, guide = "guide", 0, [phase.profile, phase.scenario]
            elif key in (ord("x"), ord("X")) and phase.phase in ("run", "paused", "hold"):
                panel, scroll = "cancel", 0
            elif key in (ord("f"), ord("F")):
                phase.rate = 3.0 if phase.rate == 1.0 else 1.0
                phase.log(f"Playback speed {phase.rate:g}x")
            elif key == ord(" ") and phase.phase in ("run", "paused"):
                phase.phase = "paused" if phase.phase == "run" else "run"

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--version", action="version", version=f"Starlight Orbit {VERSION}")
    p.add_argument("--profile", choices=PROFILES, default="balanced")
    p.add_argument("--scenario", choices=SCENARIOS, default="nominal")
    p.add_argument("--sound", action="store_true", help="Enable optional synthesized audio cues (or terminal bell)")
    p.add_argument("--sound-theme", choices=SOUND_THEMES, default="orbit")
    p.add_argument("--volume", type=int, default=DEFAULT_VOLUME, metavar="0..100")

    startup = p.add_mutually_exclusive_group()
    startup.add_argument("--guided", action="store_true", help="Open the keyboard setup wizard first")
    startup.add_argument("--explore", action="store_true", help="Open the setup, drills and sound menu first")
    p.add_argument("--reduced-motion", action="store_true")
    p.add_argument("--no-color", action="store_true")
    p.add_argument("--ascii", action="store_true")
    out = p.add_mutually_exclusive_group()
    out.add_argument("--plain", action="store_true")
    out.add_argument("--json", action="store_true", help="Print the preview plan and local checks")
    out.add_argument("--verify-demo", action="store_true", help="Run all simulated scenarios and emit JSON")
    out.add_argument("--receipt", action="store_true", help="Print the current simulation result as JSON after exiting the terminal UI")
    out.add_argument("--audio-preview", action="store_true", help="Render the selected cue bank as WAV to redirected stdout")
    args = p.parse_args(argv)
    if not 0 <= args.volume <= 100:
        p.error("--volume must be between 0 and 100")
    if args.audio_preview:
        if sys.stdout.isatty():
            p.error("redirect --audio-preview to a .wav file")
        sys.stdout.buffer.write(audition(args.sound_theme,args.volume))
        return 0
    terminal = sys.stdin.isatty() and sys.stdout.isatty() and os.getenv("TERM") not in (None, "", "dumb")
    if args.receipt and not terminal:
        p.error("--receipt needs an interactive terminal; use --verify-demo for redirected JSON")
    if args.verify_demo:
        scenarios = [verify_demo(args.profile, scenario) for scenario in SCENARIOS]
        passed = all(entry["passed"] for entry in scenarios)
        print(json.dumps({"version": VERSION, "mode": "preview-verification", "simulated": True, "installed": False,
                          "network_used": False, "passed": passed, "scenarios": scenarios}, indent=2))
        return 0 if passed else 1
    if args.json:
        print(json.dumps(receipt(args.profile, args.scenario), indent=2))
    elif args.plain or not terminal:
        plain(args.profile, args.scenario)
    else:
        try:
            import curses
            locale.setlocale(locale.LC_ALL, "")
        except (ImportError, locale.Error):
            if args.receipt:
                print("Orbit: terminal setup failed; no receipt generated.", file=sys.stderr)
                return 1
            plain(args.profile, args.scenario)
            return 0
        audio = Sound(curses)
        try:
            result = curses.wrapper(dashboard, args, curses, audio)
            if args.receipt:
                print(json.dumps(result, sort_keys=True))
        except KeyboardInterrupt:
            return 130
        except curses.error as exc:
            if args.receipt:
                print("Orbit: terminal setup failed; no receipt generated.", file=sys.stderr)
                return 1
            print(f"Orbit terminal mode unavailable ({exc}); showing plain preview.", file=sys.stderr)
            plain(args.profile, args.scenario)
        finally:
            audio.stop()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
