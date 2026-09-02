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
        self.take = self._next_take()
        self._countdown = 0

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
            elif ch == 27:                 # Esc → cancel back to menu
                self.input_buf = None
                self.lines = []
            elif ch in (8, 127):           # backspace
                self.input_buf = self.input_buf[:-1]
                self.lines[1] = self.input_buf
            elif ch >= 32:
                self.input_buf += chr(ch)
                self.lines[1] = self.input_buf
            return True
        if ch == 27:                       # ESC
            if self.mode == "tuning" and self.worker:
                self.notify("autotune runs to completion — wait")
                return True
            self.active = False
            return True
        # Finished worker threads must NOT block new keys: clear the slot
        # once its run() is done (a dead Thread object stays truthy).
        if self.worker and not self.worker.is_alive():
            self.worker = None
        if self.worker:                    # genuinely busy — ignore keys
            return True
        if ch in (ord("r"), ord("R")):
            self._start_record()
        elif ch in (ord("t"), ord("T")):
            self._start_autotune()
        elif ch in (ord("d"), ord("D")):
            self._start_diagnose()
        elif ch in (ord("s"), ord("S")):
            self.seconds = 4 if self.seconds >= 10 else self.seconds + 2
        elif ch in (ord("w"), ord("W")):
            self.word = "zero_two" if self.word == "moonlight" else "moonlight"
            self.take = self._next_take()
        elif ch in (ord("p"), ord("P")):
            self._promote()
        elif ch in (ord("i"), ord("I")):
            # type a path; empty + Enter = the fixed drop folder
            self.input_buf = ""
            self.lines = ["import path (Enter=go · empty=drop folder · "
                          "Esc=cancel):", ""]
        elif ch in (ord("e"), ord("E")):
            e = self.epochs               # 60 → 120 → 240 → 300 → 60
            self.epochs = (60 if e >= 300 else 300 if e >= 240 else e * 2)
        elif ch in (ord("g"), ord("G")):
            self._start_retrain()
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
            g = _gains()
            if best:
                self.lines = (["autotune: ✓ settled", ""]
                              + out
                              + ["", f"final: boost {g['boost']} "
                                 f"capture {g['capture']} (PA 15%)",
                                 "say the wake word now — live check:"])
            else:
                self.lines = (["autotune: no clean band found", ""]
                              + out
                              + ["", "mic hardware may be degraded —",
                                 "check with `pw-record` manually"])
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

    # ── training loop (p promote · g retrain) ─────────────────────────
    def _promote(self):
        """Copy miclab takes into the *real* training pools that
        retrain_both_v3.py reads (moonlight_pos / zerotwo_pos).

        GATED (2026-09-02): a take is promoted only if its sidecar
        <take>.score.json proves it — gate_max > 0.52 (real speech, not
        silence/line-hum) and the TARGET word's score > 0.5. Takes without
        a sidecar (scored before this existed) are left behind: re-record
        them to grade them. Non-matching takes would poison the pool with
        near-miss audio, which is exactly what retraining must NOT learn.
        """
        src_word = {"moonlight": "moonlight_pos",
                    "zero_two": "zerotwo_pos"}[self.word]
        src = os.path.join(MICLAB_DIR, self.word)
        dst = os.path.join(WAKEDATA, src_word)
        os.makedirs(dst, exist_ok=True)
        n = 0
        skipped = 0
        try:
            for f in sorted(os.listdir(src)):
                if not f.endswith(".wav"):
                    continue
                sc_path = os.path.join(src, f[:-4] + ".score.json")
                try:
                    with open(sc_path) as sf:
                        sc = json.load(sf)
                    target = ("moonlight_best" if src_word == "moonlight_pos"
                              else "zero_two_best")
                    if not (sc.get("gate_max", 0) > GOOD_GATE
                            and sc.get(target, 0) > GOOD_WORD):
                        skipped += 1
                        continue
                except (OSError, ValueError):
                    skipped += 1
                    continue
                import shutil
                shutil.copy2(os.path.join(src, f),
                             os.path.join(dst, f))
                n += 1
        except OSError as e:
            self.notify(f"promote failed: {e}")
            return
        msg = f"promoted {n} takes → {src_word}/"
        if skipped:
            msg += f"  ({skipped} skipped: low score / unscored)"
        self.notify(msg)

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
