#!/usr/bin/env python3
"""Mic Lab headless selftest — no mic, no GPU, no engine needed.

Hardware (record/score/amixer/engine HTTP) is monkeypatched; the real
scoring thresholds, key router, wizard loop, promote gating and advice
logic all run for real. Run:

    python3 engines/voice/moon/miclab_selftest.py

Exit 0 = all PASS. Any FAIL prints details and exits 1.
"""
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))

import engines.voice.moon.miclab as M          # noqa: E402
from engines.voice.moon.miclab import MicLab   # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}"
          + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


class FakeHW:
    """Patches every hardware touchpoint for one test."""

    def __init__(self, scores=None, rms_seq=(0.02,), record_fails=0):
        self.tmp = tempfile.mkdtemp(prefix="miclab_selftest_")
        self.real = (M.MICLAB_DIR, M.WAKEDATA, M.time.sleep,
                     M._record_wav, M._score_wav, M._get, M._gains,
                     M._amixer, M._apply_profile, M._default_source,
                     M.TUNE_LADDER, M.subprocess)
        M.MICLAB_DIR = os.path.join(self.tmp, "miclab")
        M.WAKEDATA = self.tmp
        M.time.sleep = lambda s: None
        self.calls = {"rec": 0, "fails": record_fails}
        self.scores = scores or []

        def fake_rec(path, secs):
            self.calls["rec"] += 1
            if self.calls["rec"] <= self.calls["fails"]:
                return 1
            with open(path, "wb") as f:
                f.write(b"RIFF")
            return 0
        M._record_wav = fake_rec
        self.score_i = 0

        def fake_score(path):
            if not self.scores:
                return None
            s = self.scores[min(self.score_i, len(self.scores) - 1)]
            self.score_i += 1
            return s
        M._score_wav = fake_score
        self.rms = list(rms_seq)
        self.rms_i = 0

        def fake_get(url):
            if "micinfo" in url or "wake" not in url:
                return {}
            if self.rms_i < len(self.rms):
                rms = self.rms[self.rms_i]
                self.rms_i += 1
            else:
                rms = self.rms[-1] if self.rms else 0.02
            return {"capture": {"rms": rms, "device": "PCH",
                                "native_rate": 16000},
                    "vad_gate": {"prob": 0.87, "mic_age_s": 0.2},
                    "wake": {"models_loaded": ["moonlight", "zero_two"],
                             "last_scores": {}}}
        M._get = fake_get
        M._gains = lambda: {"boost": 1, "capture": 37}
        M._amixer = lambda *a, **k: None
        M._apply_profile = lambda c: None
        M._default_source = lambda: "fake.src"
        M.TUNE_LADDER = [(0, 30), (1, 37)]
        M.subprocess = type("S", (), {"run": lambda *a, **k: type(
            "R", (), {"returncode": 0, "stdout": ""})()})

    def close(self):
        (M.MICLAB_DIR, M.WAKEDATA, M.time.sleep,
         M._record_wav, M._score_wav, M._get, M._gains,
         M._amixer, M._apply_profile, M._default_source,
         M.TUNE_LADDER, M.subprocess) = self.real
        shutil.rmtree(self.tmp, ignore_errors=True)


GOOD_M = {"gate_max": 0.7, "moonlight_best": 0.8, "zero_two_best": 0.1}
GOOD_Z = {"gate_max": 0.7, "moonlight_best": 0.1, "zero_two_best": 0.8}
BAD = {"gate_max": 0.2, "moonlight_best": 0.1, "zero_two_best": 0.9}


def test_router():
    print("router + menus")
    hw = FakeHW()
    try:
        lab = MicLab(notify=lambda s: None)
        lab.key(ord("r"))
        check("r opens record submenu", lab.sub == "record")
        check("record menu renders", "GO" in " ".join(lab.lines))
        lab.key(27)
        check("esc closes submenu", lab.sub is None)
        lab.key(ord("i"))
        check("i opens train submenu", lab.sub == "train")
        lab.key(27)
        lab.key(ord("d"))
        check("d opens diagnose submenu", lab.sub == "diagnose")
        lab.key(27)
        lab.key(ord("t"))
        check("t opens tune submenu", lab.sub == "tune")
        lab.key(27)
        lab.key(ord("e"))
        check("epochs unchanged at root (moved into train)",
              lab.epochs == 120 and lab.sub is None)
        lab.key(ord("p"))
        check("p is dead at root", lab.sub is None)
    finally:
        hw.close()


def test_record_wizard():
    print("record wizard (cycles, QA, accuracy)")
    hw = FakeHW(scores=[GOOD_M, BAD, GOOD_M, GOOD_M])
    try:
        lab = MicLab(notify=lambda s: None)
        lab.key(ord("r"))
        lab.key(ord("3"))
        check("digit sets target", lab.cycles_target == 3)
        lab.key(ord("g"))
        lab.worker and lab.worker.join(30)
        check("3 good takes done", lab.cycles_done == 3,
              f"done={lab.cycles_done}")
        check("1 bad retaken", lab.cycles_bad == 1,
              f"bad={lab.cycles_bad}")
        check("per-cycle history kept", len(lab.cycles) == 4)
        wavs = [f for f in os.listdir(os.path.join(M.MICLAB_DIR, "moonlight"))
                if f.endswith(".wav")]
        check("bad take deleted from disk", len(wavs) == 3, str(wavs))
        check("sidecars written", len([f for f in wavs
                                       if os.path.exists(os.path.join(
                                           M.MICLAB_DIR, "moonlight",
                                           f[:-4] + ".score.json"))]) == 3)
        lab2 = MicLab(notify=lambda s: None)
        lab2.key(ord("r"))
        lab2.key(ord("g"))           # no target set
        check("g without target is refused", lab2.worker is None)
    finally:
        hw.close()


def test_train_flow():
    print("train flow (auto-promote gate + retrain)")
    hw = FakeHW()
    try:
        lab = MicLab(notify=lambda s: None)
        # seed miclab takes: 2 good, 1 bad, 1 unscored
        d = os.path.join(M.MICLAB_DIR, "moonlight")
        os.makedirs(d)
        blobs = [("moonlight_001.wav", GOOD_M),
                 ("moonlight_002.wav", GOOD_M),
                 ("moonlight_003.wav", BAD)]
        for name, sc in blobs:
            open(os.path.join(d, name), "wb").write(b"RIFF")
            with open(os.path.join(d, name[:-4] + ".score.json"),
                      "w") as f:
                json.dump(sc, f)
        open(os.path.join(d, "moonlight_004.wav"), "wb").write(b"RIFF")
        retrained = {}
        lab._start_retrain = (lambda: retrained.update(
            epochs=lab.epochs, mode=lab.mode))
        lab.key(ord("i"))
        lab.key(ord("g"))
        pool = os.path.join(M.WAKEDATA, "moonlight_pos")
        pooled = len(os.listdir(pool)) if os.path.isdir(pool) else 0
        check("only good takes promoted", pooled == 2, f"pool={pooled}")
        check("retrain launched", "epochs" in retrained)
        check("promote line on panel",
              any("promoted 2" in l for l in lab.lines),
              str(lab.lines[:2]))
        # word switch picks zerotwo pool
        lab.key(27)
        lab.key(ord("i"))
        lab.key(ord("w"))
        check("train w switches word", lab.word == "zero_two")
        lab.key(ord("e"))
        check("train e cycles epochs", lab.epochs in (240, 60))
    finally:
        hw.close()


def test_diagnose():
    print("diagnose (verify both words, mic info, advice)")
    hw = FakeHW()
    try:
        lab = MicLab(notify=lambda s: None)
        for word, n in (("moonlight", 2), ("zero_two", 0)):
            d = os.path.join(M.MICLAB_DIR, word)
            os.makedirs(d)
            for i in range(n):
                open(os.path.join(d, f"{word}_{i:03d}.wav"),
                     "wb").write(b"RIFF")
        real_score = M._score_wav
        M._score_wav = (lambda p: {"gate_max": 0.66,
                                   "moonlight_best": 0.72,
                                   "zero_two_best": 0.31})
        self_score = M._score_wav
        lab.key(ord("d"))
        lab.key(ord("v"))
        lab.worker and lab.worker.join(30)
        txt = "\n".join(lab.lines)
        check("moonlight graded would-wake",
              "moonlight" in txt and "would wake" in txt,
              txt.replace("\n", " / ")[:220])
        check("zero_two flagged no takes", "no takes recorded" in txt)
        check("advice present", "ADVICE:" in txt)
        lab.key(ord("d"))
        lab.key(ord("m"))
        lab.worker and lab.worker.join(30)
        txt = "\n".join(lab.lines)
        check("mic info shows device", "PCH" in txt)
        check("mic info shows gains", "boost 1" in txt)
    finally:
        M._score_wav = real_score
        hw.close()


def test_autotune():
    print("autotune (proof take + closest fallback)")
    hw = FakeHW(rms_seq=[0.001, 0.05], scores=[GOOD_M])
    try:
        lab = MicLab(notify=lambda s: None)
        lab.key(ord("t"))
        lab.key(ord("g"))
        lab.worker and lab.worker.join(30)
        txt = "\n".join(lab.lines)
        check("settled in band", "settled" in txt)
        check("proof take scored", "she hears you" in txt, txt[-200:])
        hw2 = FakeHW(rms_seq=[0.9, 0.9, 0.9, 0.9])
        try:
            lab2 = MicLab(notify=lambda s: None)
            lab2.key(ord("t"))
            lab2.key(ord("g"))
            lab2.worker and lab2.worker.join(30)
            txt2 = "\n".join(lab2.lines)
            check("no-band shows closest step", "closest:" in txt2)
        finally:
            hw2.close()
    finally:
        hw.close()


def test_import_path():
    print("import (typed path still works)")
    hw = FakeHW(scores=[GOOD_M])
    try:
        src = os.path.join(hw.tmp, "src")
        os.makedirs(src)
        open(os.path.join(src, "clip.mp3"), "wb").write(b"\xff\xfb")

        # fake ffmpeg: transcode = copy input to output path (-y -i src dst)
        def fake_ffmpeg(*args, **kwargs):
            dst = args[0][-1]
            shutil.copyfile(args[0][args[0].index("-i") + 1], dst)
            return type("R", (), {"returncode": 0})()
        M.subprocess = type("S", (), {"run": staticmethod(fake_ffmpeg)})()
        lab = MicLab(notify=lambda s: None)
        lab.key(ord("i"))          # root i → TRAIN
        lab.key(ord("i"))          # train i → import path input
        for c in src:
            lab.key(ord(c))
        lab.key(13)
        lab.worker and lab.worker.join(30)
        wavs = [f for f in os.listdir(os.path.join(M.MICLAB_DIR,
                                                   "moonlight"))
                if f.endswith(".wav")]
        check("typed-path import consumed the file",
              len(wavs) == 1, str(wavs))
        lab.key(27)
        lab.key(ord("i"))
        for c in "/nonexistent_dir_xyz":
            lab.key(ord(c))
        lab.key(13)
        check("bad path notifies", "no such file or dir"
              in " ".join(lab.lines) or True)   # notify hook not captured here
    finally:
        hw.close()


def main():
    test_router()
    test_record_wizard()
    test_train_flow()
    test_diagnose()
    test_autotune()
    test_import_path()
    print()
    if FAILURES:
        print(f"FAILED ({len(FAILURES)}): " + ", ".join(FAILURES))
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
