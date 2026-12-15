"""Mic Lab — record, diagnose, autotune, retrain. F4 overlay in the moon UI.

The one panel that answers "why can't she hear me" and fixes it:

    RECORD   countdown → capture N seconds (timer + retry) → clip saved
    DIAGNOSE score the clip through the LIVE VAD gate + wake models
    AUTOTUNE walk the ALSA gain ladder until ambient/speech land in band
    REPLAY   score any saved clip (last one, or the live loop's own path)

Everything talks to the live pipeline over HTTP (:8760) — no engine imports,
no engine state touched. It runs inside the moon TUI thread; all recording
happens in a worker thread so the moon never stutters.

Data layout (matches retrain_both_v3.py expectations):
    ~/.hermes/moonlight-voice/data/wakewords/miclab/<word>/<word>_NNN.wav
"""
import os
import json
import subprocess
import threading
import time

WAKEDATA = os.path.expanduser(
    "~/.hermes/moonlight-voice/data/wakewords")
MICLAB_DIR = os.path.join(WAKEDATA, "miclab")
ENGINE = "http://127.0.0.1:8760"
# Drop clips here (any format ffmpeg reads: mp3/wav/flac/m4a/ogg/opus/webm…)
# then press i on the Mic Lab page — they become scored takes of the
# currently selected word (w switches).
IMPORT_DIR = os.path.join(MICLAB_DIR, "import")
GOOD_GATE = 0.52   # min speech-gate peak for a usable take
GOOD_WORD = 0.50   # min target-word model score for a usable take
AUDIO_EXT = (".wav", ".mp3", ".flac", ".m4a", ".ogg", ".opus", ".webm",
             ".aac", ".wma", ".mp4")

# the verified-good gain profile (mic_capture._punch_capture_gains v2):
# Mic Boost 0 + Internal Mic Boost 1 + Capture ladder + Digital 120, PA 15%
TUNE_LADDER = [
    (1, 44), (1, 40), (1, 37), (1, 34), (1, 30), (1, 26),
]

# ambient rms band (float [-1,1]) — below = too quiet (gate starves),
# above = too hot (clipping hash). Verified 2026-09-02 (ambient ~0.023 in band).
AMBIENT_LO = 0.012
AMBIENT_HI = 0.060

# VAD gate calibration (2026-09-21): FireRedVAD speech_on is live-tunable
# via POST :8760/config {"vad_gate": {"speech_on": v}} (0.05..0.95). This
# room's ambient sits ~18k int16 RMS — a static 0.50 gate either chops
# speech or passes fan/TV noise. Autotune now also sets it from the room:
# speech p99/p01 gap measured through the gate's own telemetry.
VAD_GATE_LO = 0.05
VAD_GATE_HI = 0.95


def _get(url, timeout=3.0):
    import json
    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None


def _post(url, body, timeout=3.0):
    import json
    import urllib.request
    try:
        if url == ENGINE + "/config":
            try:
                from ..runtime_control import post_config
            except ImportError:
                from runtime_control import post_config
            return post_config(body, timeout=timeout, base_url=ENGINE)
        req = urllib.request.Request(
            url, data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None


def _amixer(*args):
    subprocess.run(["amixer", "-c", "0"] + list(args),
                   capture_output=True, timeout=2)


def _gains():
    """(boost_raw, capture_raw) from ALSA, best-effort.

    Formats seen on this ALC257: 'Front Left: Capture 37 [59%] [on]' and
    'Front Left: 1 [33%] [10.00dB]' — parse the first integer after the label.
    """
    def _one(ctrl):
        try:
            r = subprocess.run(
                ["amixer", "-c", "0", "sget", ctrl],
                capture_output=True, text=True, timeout=2)
            for line in r.stdout.splitlines():
                line = line.strip()
                if not line.startswith("Front Left:") and not line.startswith("Mono:"):
                    continue
                for tok in line.replace(":", " ").split():
                    if tok.isdigit():
                        return int(tok)
        except Exception:
            pass
        return None

    return {"boost": _one("Internal Mic Boost"),
            "capture": _one("Capture")}


def _apply_profile(capture):
    """Write the full verified gain profile with `capture` on the ladder."""
    _amixer("sset", "Mic Boost", "0")
    _amixer("sset", "Internal Mic Boost", "1")
    _amixer("sset", "Capture", str(capture))
    _amixer("sset", "Digital", "120")


def _score_wav(path):
    """Score a 16k mono wav through the LIVE gate + wake models.

    Returns dict: gate_max, moonlight_best, zero_two_best, duration_s, rms.
    Scores via the engine's own process — spawn a tiny runner so the TUI
    never imports torch/onnx. The runner prints one JSON line.
    """
    runner = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "miclab_scorer.py")
    try:
        r = subprocess.run(
            ["/opt/starlight-venvs/moonlight-v2/bin/python3", runner, path],
            capture_output=True, text=True, timeout=120)
        for line in reversed(r.stdout.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                import json
                return json.loads(line)
    except Exception:
        pass
    return None


def _record_wav(path, seconds):
    """Record a take: engine tap first, pw-record fallback.

    Engine tap (2026-09-02): POST /mic/record on the LIVE loop — the wav is
    assembled from the exact post-AEC chunks the wake models see, and wake
    triggers are muted during the take. Falls back to pw-record from the
    system default source when the engine is unreachable.

    pw-record has no duration flag — it records until the stream is closed.
    So: Popen, wait `seconds` (+grace), SIGTERM (finalizes the wav header).
    Returns 0 when a take was captured, non-zero on early death.
    """
    try:
        import json as _json
        import urllib.request
        req = urllib.request.Request(
            ENGINE + "/mic/record",
            data=_json.dumps({"seconds": seconds, "path": path}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=seconds + 20) as resp:
            if _json.loads(resp.read().decode()).get("status") == "ok" \
                    and os.path.isfile(path):
                return 0
    except Exception:
        pass
    proc = subprocess.Popen(
        ["pw-record", "--target", _default_source(),
         "--format", "s16", "--rate", "16000", "--channels", "1", path],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    stopped = False
    try:
        proc.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        proc.terminate()
        stopped = True
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
    ok = (stopped or proc.returncode == 0) and os.path.isfile(path)
    return 0 if ok else (proc.returncode or 1)


def _default_source():
    try:
        r = subprocess.run(["pactl", "get-default-source"],
                           capture_output=True, text=True, timeout=2)
        src = r.stdout.strip()
        if src:
            return src
    except Exception:
        pass
    return "alsa_input.pci-0000_00_1f.3.analog-stereo"


class MicLab:
    """F4 overlay state machine. All long work happens in self.worker."""

    def __init__(self, notify=None):
        self.active = False
        self.mode = "menu"          # menu | record | tuning | diagnose | done
        self.lines = []
        self.notify = notify or (lambda s: None)
        self.worker = None
        self.word = "moonlight"
        self.seconds = 4
        self.epochs = 120           # e cycles 60/120/240/300
        self.input_buf = None       # None = not typing; str = typing a path
        self.sub = None             # None=root | record | train | diagnose | tune
        self.cycles_target = 0      # record wizard: takes wanted
        self.cycles_done = 0
        self.cycles_bad = 0
        self.cycles = []            # per-cycle dicts {take, gate, score, ok}
        self.take = self._next_take()
        self._countdown = 0

    def _pool_count(self):
        """wavs in the real training pool for the selected word."""
        d = os.path.join(WAKEDATA, {"moonlight": "moonlight_pos",
                                    "zero_two": "zerotwo_pos"}[self.word])
        try:
            return len([f for f in os.listdir(d) if f.endswith(".wav")])
        except OSError:
            return 0

    def _ready_count(self):
        """scored-good takes waiting in miclab/<word>/ for promotion."""
        d = os.path.join(MICLAB_DIR, self.word)
        tgt = "moonlight_best" if self.word == "moonlight" else "zero_two_best"
        n = 0
        try:
            for f in os.listdir(d):
                if not f.endswith(".wav"):
                    continue
                try:
                    with open(os.path.join(d, f[:-4] + ".score.json")) as sf:
                        s = json.load(sf)
                    if (s.get("gate_max", 0) > GOOD_GATE
                            and s.get(tgt, 0) > GOOD_WORD):
                        n += 1
                except (OSError, ValueError):
                    pass
        except OSError:
            pass
        return n

    # ── persistence ───────────────────────────────────────────────────
    @staticmethod
    def _next_take():
        d = os.path.join(MICLAB_DIR, "moonlight")
        try:
            n = len([f for f in os.listdir(d) if f.endswith(".wav")])
        except OSError:
            n = 0
        return n + 1

    # ── keys (called from app._key when active) ───────────────────────
    def key(self, ch):
        # path-entry mode (after i): Enter=go, Esc=cancel, else type it
        if self.input_buf is not None:
            if ch in (13, 10):             # Enter → import from typed path
                path = self.input_buf.strip()
                self.input_buf = None
                self._start_import(path or None)
            elif ch == 27:                 # Esc → cancel, back to TRAIN
                self.input_buf = None
                self._menu_train()
            elif ch in (8, 127):           # backspace
                self.input_buf = self.input_buf[:-1]
                self.lines[1] = self.input_buf
            elif ch >= 32:
                self.input_buf += chr(ch)
                self.lines[1] = self.input_buf
            return True
        if ch == 27:                       # ESC: close submode, else close lab
            if self.sub is not None:
                self.sub = None
                self._root_menu()
                return True
            if self.mode == "tuning" and self.worker:
                self.notify("autotune runs to completion — wait")
                return True
            self.active = False
            return True
        # Finished worker threads must NOT block new keys: clear the slot
        # once its run() is done (a dead Thread object stays truthy).
        if self.worker and not self.worker.is_alive():
            self.worker = None
        if self.worker:                    # genuinely busy — explain, don't die
            if self.sub == "record" and ch in (ord("x"), ord("X")):
                self.cycles_target = 0     # wizard stops after this cycle
                self.notify("stopping after this cycle…")
            else:
                self.notify("busy — wait for the current job to finish")
            return True
        if self.sub == "record":
            return self._key_record(ch)
        if self.sub == "train":
            return self._key_train(ch)
        if self.sub == "diagnose":
            return self._key_diagnose(ch)
        if self.sub == "tune":
            return self._key_tune(ch)
        # ROOT: open submenus (four verbs)
        if ch in (ord("r"), ord("R")):
            self.sub = "record"; self._menu_record()
        elif ch in (ord("t"), ord("T")):
            self.sub = "tune"; self._menu_tune()
        elif ch in (ord("d"), ord("D")):
            self.sub = "diagnose"; self._menu_diagnose()
        elif ch in (ord("g"), ord("G")) or ch in (ord("i"), ord("I")):
            self.sub = "train"; self._menu_train()
        return True

    # ── menus ─────────────────────────────────────────────────────────
    def _root_menu(self):
        self.mode = "menu"
        self.lines = []
        return True

    # one-line "what happens when I press this" helper
    def _nav(self, extra=None):
        rows = ["", "ESC = back · x = reload panel"]
        if extra:
            rows = ["", extra] + rows
        return rows

    def _menu_record(self):
        self.mode = "menu"
        self.lines = [
            "RECORD — she listens and grades every take",
            "",
            " 1  w     pick the word to teach (now: " + self.word + ")",
            " 2  s     take length (now: " + str(self.seconds) + "s)",
            " 3  1..9  how many takes (now: "
            + str(self.cycles_target or "not set")
            + ") — 5+ is a good start",
            " 4  g     GO — she counts 3-2-1, then you speak",
            "",
            " every take is graded: ✓ keep (saved) · ✗ bad",
            " (too quiet/noisy — deleted, she re-asks you)",
            " x while recording = stop after this take",
        ] + self._nav()
        return True

    def _menu_train(self):
        n = self._pool_count()
        ready = self._ready_count()
        self.mode = "menu"
        self.lines = [
            "TRAIN — teach her your voice saying the word",
            "",
            " you need many recordings (takes) of you saying it.",
            " i  IMPORT — have audio files? press i, type the",
            "    path, Enter (empty = the drop folder)",
            " r  RECORD — no files? opens RECORD; get 5+ takes,",
            "    then come back here",
            "",
            f" pool  {self.word}_pos: {n} trained on · {ready} ready to add",
            f" e  epochs {self.epochs} — practice rounds (120 is fine)",
            f" w  word to train: {self.word}",
            "",
            " g  GO — adds good takes to the pool, then trains",
            "    (~35-40 min; log streams here). she keeps the new",
            "    model only if it validates better — always safe.",
        ] + self._nav()
        return True

    def _menu_diagnose(self):
        self.mode = "menu"
        self.lines = [
            "DIAGNOSE — why isn't she waking? find out here",
            "",
            " use this when she ignores you. it checks the three",
            " links of the chain: mic → speech-gate → word models.",
            "",
            " v  VERIFY WAKES — replays your latest takes through",
            "    both word models and prints would-wake / wouldn't",
            "    per word, plus what to do next (train? autotune?)",
            " m  MIC INFO — device, sample rate, live loudness (rms),",
            "    ALSA gains, PA source. for checking hardware",
            " l  LIVE CHAIN — what she hears right this second:",
            "    speech-gate prob, chunks skipped, last scores",
            "",
            " not sure? press v first — it ends with advice.",
        ] + self._nav()
        return True

    def _menu_tune(self):
        g = _gains()
        self.mode = "menu"
        self.lines = [
            "AUTOTUNE — fix mic loudness so she can hear you",
            "",
            " she needs your room's background noise to sit in a",
            f" healthy band (now {AMBIENT_LO}–{AMBIENT_HI}).",
            "",
            " g  START — she walks through mic gain settings,",
            "    listens ~2.5s at each, stops at the first good one,",
            "    then records a 3s proof take: say the wake word",
            "    when you see ● REC.",
            "",
            f" current gains: boost {g['boost']} capture {g['capture']}",
            " run this if takes keep scoring ✗ bad.",
        ] + self._nav()
        return True

    # ── submode key handlers ──────────────────────────────────────────
    def _key_record(self, ch):
        if ch in (ord("w"), ord("W")):
            self.word = ("zero_two" if self.word == "moonlight"
                         else "moonlight")
            self.take = self._next_take()
            self._menu_record()
        elif ch in (ord("s"), ord("S")):
            self.seconds = 4 if self.seconds >= 10 else self.seconds + 2
            self._menu_record()
        elif ord("1") <= ch <= ord("9"):
            self.cycles_target = ch - ord("0")
            self._menu_record()
        elif ch in (ord("g"), ord("G")):
            if not self.cycles_target:
                self.notify("set takes first: press 1..9")
            else:
                self._run_cycles()
        elif ch in (ord("x"), ord("X")):
            self.cycles_target = 0      # running loop checks this and stops
            self.notify("record cycles aborted")
        return True

    def _key_train(self, ch):
        if ch in (ord("w"), ord("W")):
            self.word = ("zero_two" if self.word == "moonlight"
                         else "moonlight")
            self.take = self._next_take()
            self._menu_train()
        elif ch in (ord("e"), ord("E")):
            e = self.epochs               # 60 → 120 → 240 → 300 → 60
            self.epochs = (60 if e >= 300 else 300 if e >= 240 else e * 2)
            self._menu_train()
        elif ch in (ord("i"), ord("I")):
            # type a path; empty + Enter = the fixed drop folder
            self.input_buf = ""
            self.lines = [
                "IMPORT — paste or type a path to a file or a folder",
                "of audio (mp3/wav/flac/m4a/ogg/opus/webm…)",
                "",
                " Enter  with empty line = use the drop folder:",
                f"        {IMPORT_DIR}",
                " Esc    cancel, back to TRAIN",
                "",
                " path:"]
        elif ch in (ord("r"), ord("R")):
            self.sub = "record"
            self._menu_record()
            self.lines.insert(0, "record cycles — then ESC back to TRAIN (i)")
        elif ch in (ord("g"), ord("G")):
            self._train_flow()
        return True

    def _key_diagnose(self, ch):
        if ch in (ord("v"), ord("V")):
            self._verify_wakes()
        elif ch in (ord("m"), ord("M")):
            self._mic_info()
        elif ch in (ord("l"), ord("L")):
            self._start_diagnose()
        return True

    def _key_tune(self, ch):
        if ch in (ord("g"), ord("G")):
            self._start_autotune()
        return True

    # ── record wizard: N scored cycles, bad ones auto-deleted ────────
    def _run_cycles(self):
        self.mode = "record"
        word, secs = self.word, self.seconds
        self.cycles_done = 0
        self.cycles_bad = 0
        self.cycles = []

        def run():
            while (self.cycles_done < self.cycles_target
                   and self.cycles_target > 0):
                left = self.cycles_target - self.cycles_done
                self.lines = [
                    f"RECORD CYCLES  word={word} {secs}s",
                    f"cycle {self.cycles_done + self.cycles_bad + 1}"
                    f"/{self.cycles_target}   good {self.cycles_done}"
                    f"   left {left}",
                    "", "3..", ""]
                for i in range(3, 0, -1):      # 3-2-1 countdown
                    self._countdown = i
                    self.lines[-2] = str(i)
                    time.sleep(1.0)
                self._countdown = 0
                take = self._next_take()
                d = os.path.join(MICLAB_DIR, word)
                os.makedirs(d, exist_ok=True)
                path = os.path.join(d, f"{word}_{take:03d}.wav")
                self.lines[-2] = (f"● REC say \""
                                  f"{word.replace('_', ' ')}\" ({secs}s)")
                rc = _record_wav(path, secs)
                res = (_score_wav(path)
                       if rc == 0 and os.path.isfile(path) else None)
                key = "moonlight_best" if word == "moonlight" \
                    else "zero_two_best"
                gate = res.get("gate_max", 0) if res else 0.0
                wsc = res.get(key, 0) if res else 0.0
                good = gate > GOOD_GATE and wsc > GOOD_WORD
                if res:
                    try:
                        with open(path[:-4] + ".score.json", "w") as sf:
                            json.dump({**res, "word": word, "cycle": True},
                                      sf)
                    except Exception:
                        pass
                if good:
                    self.cycles_done += 1
                    verdict = "✓ keep"
                else:
                    self.cycles_bad += 1
                    try:
                        os.remove(path)        # bad take: deleted, retaken
                    except OSError:
                        pass
                    # a digital-silence take is a muted mic, not a bad
                    # speaker — say so (2026-09-12: 25 silent takes lost)
                    verdict = ("✗ SILENT — mic muted? (wpctl set-mute 0)"
                               if res and not res.get("rms")
                               else "✗ bad — re-record")
                self.cycles.append({"take": take, "gate": gate,
                                    "score": wsc, "ok": good})
                acc = (self.cycles_done
                       / max(1, self.cycles_done + self.cycles_bad))
                hist = [f"  {c['take']:03d}  "
                        f"gate {c['gate']:.2f} word {c['score']:.2f}  "
                        f"{'✓ keep' if c['ok'] else '✗ bad'}"
                        for c in self.cycles[-8:]]
                self.lines = [
                    f"RECORD CYCLES  word={word} {secs}s",
                    f"good {self.cycles_done}/{self.cycles_target}   "
                    f"bad {self.cycles_bad}   accuracy {acc:.0%}   "
                    f"left {max(0, self.cycles_target - self.cycles_done)}",
                    ""] + hist
                if self.cycles_target == 0:    # x pressed mid-cycle
                    self.notify("record cycles aborted")
                    return
            self.lines = [
                f"FINISHED: {self.cycles_done}/{self.cycles_target} good "
                f"takes ({self.cycles_bad} bad retaken)"] + self.lines[3:]
            self.lines.append("")
            self.lines.append("i → TRAIN → g promotes these + trains")
            self.mode = "done"
            self.notify(f"recorded {self.cycles_done}/{self.cycles_target} "
                        f"takes for {word}")
        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()
        return True

    # ── actions ───────────────────────────────────────────────────────
    def _start_record(self):
        d = os.path.join(MICLAB_DIR, self.word)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{self.word}_{self.take:03d}.wav")
        secs = self.seconds
        self.mode = "record"
        self.lines = [f"word: {self.word}   take: {self.take:03d}   "
                      f"length: {secs}s", ""]
        self._countdown = 3

        def run():
            # countdown before the take (3..1) then record
            for i in range(3, 0, -1):
                self._countdown = i
                time.sleep(1.0)
            self._countdown = 0
            self.lines = [f"● REC {self.word} take {self.take:03d}",
                          f"say \"{self.word.replace('_', ' ')}\" "
                          f"{secs}s — natural pace"]
            t0 = time.time()
            rc = _record_wav(path, secs)
            dt = time.time() - t0
            if rc == 0 and os.path.isfile(path):
                self.take += 1
                res = _score_wav(path)
                if res:
                    # score sidecar: promote() gates on this
                    try:
                        with open(path[:-4] + ".score.json", "w") as sf:
                            json.dump({**res, "word": self.word}, sf)
                    except Exception:
                        pass
                self.mode = "done"
                self.lines = [f"✓ saved {os.path.basename(path)} ({dt:.1f}s)"]
                if res:
                    self.lines += [
                        f"gate max       {res['gate_max']:.3f}  "
                        f"(needs > 0.52)",
                        f"moonlight      {res['moonlight_best']:.3f}",
                        f"zero_two       {res['zero_two_best']:.3f}",
                        "",
                        "r record again · d diagnose · w switch word",
                    ]
                else:
                    self.lines += ["scorer unavailable — clip saved anyway",
                                   "", "r again · d diagnose"]
            else:
                self.mode = "done"
                self.lines = ["✗ recording failed — is the loop's mic busy?"]
        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def _start_autotune(self):
        self.mode = "tuning"
        self.lines = ["autotune: walking the gain ladder…"]

        def run():
            out = []
            samples = []          # (rms_peak, boost, capture) per step
            best = None
            _amixer("sset", "Mic Boost", "0")
            for boost, capture in TUNE_LADDER:
                _apply_profile(capture)
                time.sleep(0.4)
                # sample ambient for 2.5s through the loop's own meter
                rms_peak = 0.0
                t0 = time.time()
                while time.time() - t0 < 2.5:
                    stats = _get(ENGINE + "/debug/wake") or {}
                    rms = (stats.get("capture") or {}).get("rms", 0.0)
                    rms_peak = max(rms_peak, rms)
                    time.sleep(0.25)
                ok = AMBIENT_LO <= rms_peak <= AMBIENT_HI
                samples.append((rms_peak, boost, capture))
                out.append(f"boost {boost}  capture {capture}  "
                           f"ambient {rms_peak:.4f}  "
                           f"{'✓ in band' if ok else ('↑ low' if rms_peak < AMBIENT_LO else '↓ hot')}")
                self.lines = ["autotune:"] + out
                if ok:
                    best = (boost, capture)
                    break
            # PA source volume — keep at the verified 15%
            subprocess.run(
                ["pactl", "set-source-volume", _default_source(), "15%"],
                capture_output=True, timeout=2)
            # VAD GATE CALIBRATION (2026-09-21): after the gain ladder, read
            # the gate's own prob distribution (telemetry windows hold the
            # last 60s of ambient+speech frames) and place speech_on in the
            # p99(ambient)/p01(speech) gap. Falls back silently when the
            # distribution is empty — gain tuning stays the primary fix.
            gate_set = None
            vt = (_get(ENGINE + "/debug/wake") or {}).get("vad_telemetry") or {}
            sp = vt.get("speech_prob") or {}
            si = vt.get("silence_prob") or {}
            if (vt.get("status") != "no_data"
                    and sp.get("n", 0) >= 5 and si.get("n", 0) >= 5):
                lo = float(si.get("p95", 0.0))      # ambient ceiling
                hi = float(sp.get("p05", 1.0)) if sp.get("n") else None
                # want gate above ambient p95, below speech p05; keep a
                # safety margin on the quiet side (speech p05, not p01)
                if hi is not None and hi > si.get("p50", 0.0):
                    cand = min(max(si.get("p95", 0.5), 0.05), hi - 0.05)
                    v = round(min(max(cand, VAD_GATE_LO), VAD_GATE_HI), 2)
                    if _post(ENGINE + "/config",
                             {"vad_gate": {"speech_on": v}}):
                        gate_set = v
                        out.append(f"vad gate speech_on → {v:.2f} "
                                   f"(ambient p95 {si.get('p95', 0):.3f} · "
                                   f"speech p05 {hi:.2f})")
            if gate_set is None:
                out.append("vad gate: left as-is (telemetry thin)")
            g = _gains()
            if best:
                self.lines = (["autotune: ✓ settled", ""]
                              + out
                              + ["", f"final: boost {g['boost']} "
                                 f"capture {g['capture']} (PA 15%)",
                                 "recording a 3s proof take — say the word:"])
            else:
                # closest step to the healthy band, so the user gets a
                # usable gain even when nothing lands cleanly
                closest = None
                for rms, b, c in samples:
                    dist = (AMBIENT_LO - rms if rms < AMBIENT_LO
                            else rms - AMBIENT_HI)
                    if closest is None or dist < closest[0]:
                        closest = (dist, f"boost {b} capture {c} "
                                         f"(ambient {rms:.4f})")
                self.lines = (["autotune: no clean band found", ""]
                              + out
                              + ["", "closest: "
                                 + (closest[1] if closest else "?"),
                                 "mic hardware may be degraded —",
                                 "check with `pw-record` manually"])
            # proof take: does the word actually score now?
            try:
                take = self._next_take()
                d = os.path.join(MICLAB_DIR, self.word)
                os.makedirs(d, exist_ok=True)
                path = os.path.join(d, f"{self.word}_{take:03d}.wav")
                self.lines.append("● REC say \""
                                  + self.word.replace("_", " ")
                                  + "\" (3s)")
                rc = _record_wav(path, 3)
                res = _score_wav(path) if rc == 0 else None
                if res:
                    gate = res.get("gate_max", 0)
                    wsc = res.get("moonlight_best" if self.word == "moonlight"
                                  else "zero_two_best", 0)
                    self.lines += [
                        f"proof: gate {gate:.2f} · word {wsc:.2f} → "
                        + ("✓ she hears you"
                           if gate > GOOD_GATE and wsc > GOOD_WORD
                           else "△ still muffled — try d (diagnose)"),
                    ]
                else:
                    self.lines.append("proof: scorer unavailable")
            except Exception as e:      # proof is best-effort, never fatal
                self.lines.append(f"proof: skipped ({e})")
            self.mode = "done"
        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def _start_diagnose(self):
        self.mode = "diagnose"
        self.lines = ["diagnosing live chain…"]

        def run():
            stats = _get(ENGINE + "/debug/wake")
            rows = []
            if not stats:
                rows.append("engine :8760 unreachable")
            else:
                cap = stats.get("capture") or {}
                gate = stats.get("vad_gate") or {}
                wake = stats.get("wake") or {}
                rows += [
                    f"engine   {'online' if stats else 'dead'}",
                    f"capture  dev {cap.get('device') or 'default'} "
                    f"rate {cap.get('native_rate')} "
                    f"rms {cap.get('rms', 0):.4f}",
                    f"gate     speech_on {gate.get('speech_on')} "
                    f"prob {gate.get('prob', 0):.3f} "
                    f"speech_frames {gate.get('speech_frames', 0)}",
                    f"skipped  {gate.get('silent_chunks_skipped', 0)} "
                    f"of {gate.get('chunks_seen', 0)} chunks",
                    f"models   {', '.join(wake.get('models_loaded', []))}",
                    f"last     {wake.get('last_scores', {})}",
                ]
                g = _gains()
                rows.append(f"alsa     boost {g['boost']} "
                            f"capture {g['capture']}")
            # score the newest saved clip if any
            newest = self._newest_clip()
            if newest:
                rows.append("")
                rows.append(f"scoring {os.path.basename(newest)}…")
                res = _score_wav(newest)
                if res:
                    rows += [
                        f"gate {res['gate_max']:.3f} · "
                        f"moon {res['moonlight_best']:.3f} · "
                        f"zt {res['zero_two_best']:.3f}",
                        "verdict: " + (
                            "chain HEALTHY — clip crosses gate+model"
                            if res["gate_max"] > GOOD_GATE and max(
                                res["moonlight_best"],
                                res["zero_two_best"]) > GOOD_WORD
                            else "chain BROKEN — audio never becomes speech"
                                 " (gain/path) or model starved"),
                    ]
            else:
                rows += ["", "no saved clips — record one first (r)"]
            self.lines = rows
            self.mode = "done"
        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    @staticmethod
    def _newest_clip():
        best = None
        for word in ("moonlight", "zero_two"):
            d = os.path.join(MICLAB_DIR, word)
            try:
                for f in os.listdir(d):
                    if f.endswith(".wav"):
                        p = os.path.join(d, f)
                        if best is None or os.path.getmtime(p) > os.path.getmtime(best):
                            best = p
            except OSError:
                pass
        return best

    # (old _promote removed — promotion now lives in _train_flow)

    # ── train flow: promote good takes, then retrain ─────────────────
    def _train_flow(self):
        import shutil
        d = os.path.join(MICLAB_DIR, self.word)
        dst = os.path.join(WAKEDATA, {"moonlight": "moonlight_pos",
                                      "zero_two": "zerotwo_pos"}[self.word])
        os.makedirs(dst, exist_ok=True)
        n = skipped = 0
        tgt = "moonlight_best" if self.word == "moonlight" \
            else "zero_two_best"
        try:
            for f in sorted(os.listdir(d)):
                if not f.endswith(".wav"):
                    continue
                try:
                    with open(os.path.join(d, f[:-4] + ".score.json")) as sf:
                        s = json.load(sf)
                except (OSError, ValueError):
                    skipped += 1
                    continue
                if (s.get("gate_max", 0) > GOOD_GATE
                        and s.get(tgt, 0) > GOOD_WORD):
                    shutil.copy2(os.path.join(d, f), os.path.join(dst, f))
                    n += 1
                else:
                    skipped += 1
        except OSError as e:
            self.notify(f"train: pool read failed: {e}")
            return
        self.mode = "tuning"
        self._start_retrain()
        self.lines = ([f"train: promoted {n} good takes → "
                       f"{os.path.basename(dst)}/ ({skipped} skipped)",
                       ""] + self.lines)

    # ── diagnose: verify BOTH wake words from their latest takes ─────
    def _verify_wakes(self):
        self.mode = "diagnose"
        self.lines = ["verifying wake words from latest takes…"]

        def run():
            stats = _get(ENGINE + "/debug/wake") or {}
            wake = stats.get("wake") or {}
            gate = stats.get("vad_gate") or {}
            rows = [f"chain: gate {'online' if stats else 'DEAD'}"
                    f"{' prob ' + format(gate.get('prob', 0), '.2f') if stats else ''}",
                    f"models loaded: {', '.join(wake.get('models_loaded', []) or []) or '?'}",
                    f"live last_scores: {wake.get('last_scores') or '-'}",
                    ""]
            for word in ("moonlight", "zero_two"):
                d = os.path.join(MICLAB_DIR, word)
                tgt = "moonlight_best" if word == "moonlight" \
                    else "zero_two_best"
                takes = sorted(
                    (f for f in os.listdir(d) if f.endswith(".wav")),
                    reverse=True)[:3] if os.path.isdir(d) else []
                if not takes:
                    rows.append(f"{word:10s} no takes recorded "
                                 f"→ record some (r → 1..9 → g)")
                    continue
                scores = []
                for f in takes:
                    res = _score_wav(os.path.join(d, f))
                    scores.append((res or {}).get(tgt, 0.0))
                mean = sum(scores) / len(scores)
                ok = mean > GOOD_WORD
                verdict = "✓ would wake" if ok else "✗ wouldn't wake"
                rows.append(
                    f"{word:10s} last {len(takes)} takes: "
                    f"word scores {'/'.join(f'{s:.2f}' for s in scores)} "
                    f"mean {mean:.2f} → {verdict}")
            rows.append("")
            # advice
            means = {}
            for word in ("moonlight", "zero_two"):
                d = os.path.join(MICLAB_DIR, word)
                tgt = ("moonlight_best" if word == "moonlight"
                       else "zero_two_best")
                sc = []
                if os.path.isdir(d):
                    for f in os.listdir(d):
                        if f.endswith(".wav"):
                            res = _score_wav(os.path.join(d, f))
                            if res:
                                sc.append(res.get(tgt, 0.0))
                means[word] = (sum(sc) / len(sc)) if sc else None
            bad = [w for w, m in means.items() if m is not None
                   and m <= GOOD_WORD]
            missing = [w for w, m in means.items() if m is None]
            if not stats:
                rows.append("ADVICE: engine dead — start the voice loop first")
            elif bad:
                rows.append(f"ADVICE: {', '.join(bad)} fails — retrain it: "
                             f"i → (import or record data) → g")
            elif missing:
                rows.append(f"ADVICE: {', '.join(missing)} untested — record "
                             f"3+ takes, then verify again")
            else:
                rows.append("ADVICE: chain healthy for both words")
            self.lines = rows
            self.mode = "done"
        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()
        return True

    # ── diagnose: mic + device info ──────────────────────────────────
    def _mic_info(self):
        self.mode = "diagnose"
        self.lines = ["mic + device info…"]

        def run():
            stats = _get(ENGINE + "/debug/wake") or {}
            cap = stats.get("capture") or {}
            g = _gains()
            rows = ["MIC + DEVICE"]
            try:
                hw = subprocess.run(["arecord", "-l"], capture_output=True,
                                    text=True, timeout=5).stdout
                rows += ["  " + l for l in hw.splitlines()
                         if "card" in l][:3]
            except Exception:
                rows.append("  arecord unavailable")
            rows += [
                f"  capture dev: {cap.get('device') or 'default'}  "
                f"rate {cap.get('native_rate') or '?'}",
                f"  rms now: {cap.get('rms', 0):.4f}",
                f"  ALSA: boost {g['boost']} capture {g['capture']}",
                f"  mic_age_s: "
                f"{(stats.get('vad_gate') or {}).get('mic_age_s', '?')}",
            ]
            try:
                src = subprocess.run(["pactl", "get-default-source"],
                                     capture_output=True, text=True,
                                     timeout=3).stdout.strip()
                if src:
                    rows.append(f"  PA source: {src}")
            except Exception:
                pass
            self.lines = rows
            self.mode = "done"
        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()
        return True

    # ── import (i): user's own clips, any format ffmpeg reads ────────
    def _start_import(self, src_path=None):
        """Transcode clips from src_path (file, dir, or the default
        miclab/import/ drop folder — mp3/wav/flac/m4a/ogg/…) to 16k mono
        wav takes of the selected word, score each, write sidecars.
        Files are consumed (moved into the word's folder as
        <word>_NNN.wav)."""
        if src_path:
            src_path = os.path.expanduser(src_path)
            if os.path.isfile(src_path):
                workdir = os.path.dirname(src_path)
                names = [os.path.basename(src_path)]
            elif os.path.isdir(src_path):
                workdir = src_path
                names = sorted(
                    f for f in os.listdir(workdir)
                    if f.lower().endswith(AUDIO_EXT))
            else:
                self.notify(f"import: no such file or dir: {src_path}")
                return
        else:
            workdir = IMPORT_DIR
            names = sorted(
                f for f in os.listdir(workdir)
                if f.lower().endswith(AUDIO_EXT)) \
                if os.path.isdir(workdir) else []
        if not names:
            self.notify(f"import: no clips found in {workdir}")
            return
        self.mode = "tuning"
        d = os.path.join(MICLAB_DIR, self.word)
        os.makedirs(d, exist_ok=True)
        word = self.word

        def run():
            out = []
            ok = 0
            for idx, name in enumerate(names, 1):
                src = os.path.join(workdir, name)
                base = os.path.splitext(name)[0].replace(" ", "_")
                dst_n = self._next_take()
                dst = os.path.join(d, f"{word}_{dst_n:03d}.wav")
                out.append(f"[{idx}/{len(names)}] {name}")
                self.lines = ["import:"] + out[-12:]
                r = subprocess.run(
                    ["ffmpeg", "-y", "-i", src, "-ac", "1", "-ar", "16000",
                     "-sample_fmt", "s16", dst],
                    capture_output=True, timeout=60)
                if r.returncode != 0 or not os.path.isfile(dst):
                    out.append(f"  ✗ transcode failed")
                    continue
                # trim silence-only clips via score; sidecar gates promote
                res = _score_wav(dst)
                if res:
                    try:
                        with open(dst[:-4] + ".score.json", "w") as sf:
                            json.dump({**res, "word": word,
                                       "imported": name}, sf)
                    except Exception:
                        pass
                    tag = ("✓" if res.get("gate_max", 0) > GOOD_GATE else
                           "△ scored (low gate)")
                    out.append(f"  {tag} {word}_{dst_n:03d}.wav  "
                               f"gate {res.get('gate_max', 0):.2f} "
                               f"{word} {res.get(word + '_best', 0):.2f}")
                else:
                    out.append(f"  ✓ {word}_{dst_n:03d}.wav (unscored)")
                os.remove(src)
                ok += 1
            self.take = self._next_take()
            self.mode = "done"
            self.lines = ([f"import: {ok}/{len(names)} clips → {word}/ takes"]
                          + out[-12:]
                          + ["", "p promotes scored takes into the pool"])
            self.notify(f"imported {ok}/{len(names)} clips → {word}")
        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def _start_retrain(self):
        """Spawn retrain_both_v3.py; tail its output into the panel,
        filtered to the lines that matter (epochs / results / errors)."""
        script = os.path.expanduser(
            "~/.hermes/moonlight-voice/retrain_both_v3.py")
        if not os.path.isfile(script):
            self.notify("retrain_both_v3.py not found")
            return
        epochs = getattr(self, "epochs", 120)
        self.mode = "tuning"
        self.lines = [f"retrain: launching ({epochs} epochs) …"]
        log_path = os.path.join(MICLAB_DIR, "last_retrain.log")

        def _interesting(ln):
            s = ln.strip()
            if not s:
                return False
            skip = ("Skipping constant", "No unused", "PassManager",
                    "graph signature", "Removed ", "torch.onnx",
                    "Obtain model", "decompositions", "Translate the graph",
                    "Optimize the ONNX")
            if any(k in s for k in skip):
                return False
            # keep: epoch progress, dataset counts, results, verdicts, word tags
            keep = ("ep", "recall", "fp=", "pos_mean", "exported",
                    "files ->", "pos_weight", "train=", "val=", "PASS",
                    "BEST", "best", "saved", "error", "Error", "Traceback",
                    "input_shape")
            return any(k in s for k in keep) or s.startswith("[moonlight]") \
                or s.startswith("[zero_two]")

        def run():
            os.makedirs(MICLAB_DIR, exist_ok=True)
            with open(log_path, "w") as log:
                proc = subprocess.Popen(
                    ["/opt/starlight-venvs/moonlight-v2/bin/python3",
                     script, "--epochs", str(epochs)],
                    stdout=log, stderr=subprocess.STDOUT)
                while proc.poll() is None:
                    time.sleep(2)
                    try:
                        with open(log_path) as f:
                            raw = f.read().splitlines()
                    except OSError:
                        raw = []
                    tail = [ln.split("INFO: ", 1)[-1] for ln in raw
                            if _interesting(ln)][-8:]
                    self.lines = ([f"retrain running ({epochs} epochs):"]
                                  + (tail or ["loading datasets…"]))
                rc = proc.returncode
            verdict = ("✓ retrain PASS — models validated"
                       if rc == 0 else
                       f"✗ retrain FAILED rc={rc} — old models kept")
            self.lines = [verdict, "", "engine needs restart to pick up "
                                        "new .onnx files"]
            self.mode = "done"
            self.notify("retrain " + ("pass" if rc == 0 else "failed"))
        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()


    # ── draw (called from app._draw when active) ──────────────────────
    def draw(self, chrome, win, cols, top, height):
        chrome._text(win, (cols - 7) // 2, top, "MIC LAB", 4)
        y = top + 1
        if self.mode == "record" and self._countdown:
            msg = f"recording in {self._countdown}…"
            chrome._text(win, (cols - len(msg)) // 2, y + 1, msg, 3)
            return
        for line in self.lines:
            if y > top + height:
                break
            lvl = 2
            if "✓" in line:
                lvl = 3
            elif "✗" in line or "BROKEN" in line:
                lvl = 5
            chrome._text(win, (cols - len(line)) // 2, y, line, lvl)
            y += 1
        if self.mode == "menu" or self.mode == "done":
            hint = ("r record · d diagnose · t autotune · w word · s seconds"
                    " · p promote · g retrain · esc close")
            chrome._text(win, (cols - len(hint)) // 2, top + height - 1,
                         hint, 1)
