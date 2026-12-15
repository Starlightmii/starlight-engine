#!/usr/bin/env python3
"""P1 fixtures — record the 13 ground-truth sentences and annotate VAD timing.

Run with the moonlight-v2 venv (soundfile + numpy + omnivad):
  /opt/starlight-venvs/moonlight-v2/bin/python tools/record_fixtures.py [record] [01 06 ...]
  /opt/starlight-venvs/moonlight-v2/bin/python tools/record_fixtures.py annotate [--force]
  /opt/starlight-venvs/moonlight-v2/bin/python tools/record_fixtures.py status

Layout (repo-root tests/asr_fixtures/):
  NN_slug.wav   16 kHz mono s16, 0.5 s silence padded before and after
  NN_slug.txt   exact sentence (the ground-truth transcript)
  NN_slug.json  {"onset_ms", "last_voiced_ms", ...} from Starlight's existing
                FireRedVAD/omnivad config (same params as VADGateFireRed)
"""
from __future__ import annotations

import argparse
import json
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "tests" / "asr_fixtures"
SAMPLE_RATE = 16000
PAD_S = 0.5
FRAME_SAMPLES = 160
VAD_CONFIG = dict(
    threshold=0.5,
    smooth_window_size=5,
    pad_start_frame=5,
    min_speech_frame=8,
    max_speech_frame=2000,
    min_silence_frame=20,
)

FIXTURES = [
    ("01", "start_moonlight_parakeet_cuda",
     "Hey Starlight, start Moonlight with the Parakeet model on CUDA.", None),
    ("02", "llama_cpp_running",
     "Is llama c p p running right now?", None),
    ("03", "switch_voice_gpt_sovits",
     "Switch the voice to GPT SoVITS and restart the TTS.", None),
    ("04", "compare_parakeet_nemotron",
     "Compare Parakeet and Nemotron on my Linux laptop.", None),
    ("05", "python_pytorch_vad",
     "Run the Python script with PyTorch and check the VAD.", None),
    ("06", "weather_tomorrow",
     "What's the weather like tomorrow morning?", None),
    ("07", "remind_call_mother",
     "Remind me to call my mother this evening.", None),
    ("08", "volume_down",
     "Turn the volume down a little.", None),
    ("09", "smaller_model_pause",
     "I think we should go with the smaller model.",
     "I think we should <pause ~0.6 s> go with the smaller model."),
    ("10", "quiet_thanks",
     "Okay, that sounds good, thank you. (quiet voice)", None),
    ("fp1", "lake_sunlight",
     "The sunlight was bright over the lake this morning.", None),
    ("fp2", "friend_camera",
     "My friend bought a new camera yesterday.", None),
    ("fp3", "bedtime_story",
     "Can you read me a short story before bed?", None),
]

_TEXT_OVERRIDES = {
    "10": "Okay, that sounds good, thank you.",
}


def _fixture_text(fx) -> str:
    fid, _slug, text, _display = fx
    return _TEXT_OVERRIDES.get(fid, text)


def _select_recorder() -> str:
    if shutil.which("pw-record"):
        return "pw-record"
    if shutil.which("arecord"):
        return "arecord"
    raise SystemExit("neither pw-record nor arecord found")


def _run_recorder(recorder: str, out_path: Path) -> None:
    if recorder == "pw-record":
        cmd = ["pw-record", "--rate", str(SAMPLE_RATE), "--channels", "1",
               "--format", "s16", str(out_path)]
    else:
        cmd = ["arecord", "-q", "-t", "raw", "-f", "S16_LE", "-c", "1",
               "-r", str(SAMPLE_RATE), "-D", "default", str(out_path)]
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    input("   recording — press Enter to STOP ")
    proc.send_signal(signal.SIGINT)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _load_recording(recorder: str, out_path: Path) -> np.ndarray:
    if recorder == "arecord":
        raw = out_path.read_bytes()
        audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        return audio
    import soundfile as sf
    data, sr = sf.read(str(out_path), dtype="float32", always_2d=False)
    if data.ndim > 1:
        data = data.mean(axis=1)
    if sr != SAMPLE_RATE:
        raise SystemExit(f"recorder produced {sr} Hz, expected {SAMPLE_RATE}")
    return data.astype(np.float32)


def _annotate_file(wav_path: Path) -> dict | None:
    import soundfile as sf
    try:
        from omnivad import OmniStreamVAD
    except ImportError:
        return None
    audio, sr = sf.read(str(wav_path), dtype="float32", always_2d=False)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    vad = OmniStreamVAD(model_path=None, **VAD_CONFIG)
    first_frame = None
    last_frame = None
    for i in range(len(audio) // FRAME_SAMPLES):
        result = vad.process(audio[i * FRAME_SAMPLES:(i + 1) * FRAME_SAMPLES])
        if result is None:
            continue
        if result.is_speech:
            if first_frame is None:
                first_frame = i
            last_frame = i
    return {
        "fixture": wav_path.stem,
        "wav": wav_path.name,
        "sample_rate": int(sr),
        "duration_ms": int(round(len(audio) / sr * 1000)),
        "onset_ms": first_frame * 10 if first_frame is not None else None,
        "last_voiced_ms": (last_frame + 1) * 10 if last_frame is not None else None,
        "vad": {k: v for k, v in VAD_CONFIG.items()},
        "analyzed_unix": round(time.time(), 3),
    }


def _write_json(wav_path: Path, payload: dict) -> None:
    wav_path.with_suffix(".json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _record_one(recorder: str, fx) -> bool:
    fid, slug, text, display = fx
    display = display or text
    wav_path = FIXTURE_DIR / f"{fid}_{slug}.wav"
    print()
    print("─" * 72)
    print(f"[{fid}] {display}")
    if fid == "09":
        print("     (deliver with a ~0.6 s pause at the marker)")
    print("─" * 72)
    started = input("   press Enter to START recording (s=skip q=quit) ")
    if started.strip().lower() == "s":
        return True
    if started.strip().lower() == "q":
        return False

    tmp_suffix = ".rec.wav" if recorder == "pw-record" else ".rec.raw"
    while True:
        with tempfile.NamedTemporaryFile(
                dir=str(FIXTURE_DIR), suffix=tmp_suffix, delete=False) as tf:
            tmp_path = Path(tf.name)
        try:
            try:
                _run_recorder(recorder, tmp_path)
                audio = _load_recording(recorder, tmp_path)
            except Exception as e:
                if recorder == "pw-record":
                    print(f"   pw-record failed ({e}) — falling back to arecord")
                    recorder = "arecord"
                    tmp_path = tmp_path.with_suffix(".raw")
                    _run_recorder(recorder, tmp_path)
                    audio = _load_recording(recorder, tmp_path)
                else:
                    raise
        finally:
            for p in {tmp_path, tmp_path.with_suffix(".raw"), tmp_path.with_suffix(".wav")}:
                p.unlink(missing_ok=True)

        dur = len(audio) / SAMPLE_RATE
        rms = float(np.sqrt(np.mean(audio ** 2))) if len(audio) else 0.0
        peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
        print(f"   captured {dur:.2f}s  rms={rms:.4f}  peak={peak:.3f}")
        if dur < 0.4:
            print("   !! too short — record again")
        action = input("   [Enter] keep  [r] re-record  [s] skip  [q] quit ").strip().lower()
        if action == "q":
            return False
        if action == "s":
            return True
        if action != "r":
            break

    pad = np.zeros(int(PAD_S * SAMPLE_RATE), dtype=np.float32)
    padded = np.concatenate([pad, audio, pad])
    import soundfile as sf
    sf.write(str(wav_path), padded, SAMPLE_RATE, subtype="PCM_16")
    wav_path.with_suffix(".txt").write_text(_fixture_text(fx) + "\n", encoding="utf-8")
    payload = _annotate_file(wav_path)
    if payload is not None:
        _write_json(wav_path, payload)
        print(f"   saved {wav_path.name}  onset={payload['onset_ms']}ms "
              f"last_voiced={payload['last_voiced_ms']}ms")
    else:
        print(f"   saved {wav_path.name} (omnivad missing — run `annotate` later)")
    return True


def cmd_record(args) -> int:
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    recorder = _select_recorder()
    print(f"recorder: {recorder}   output: {FIXTURE_DIR}")
    wanted = set(args.ids)
    for fx in FIXTURES:
        if wanted and fx[0] not in wanted:
            continue
        wav_path = FIXTURE_DIR / f"{fx[0]}_{fx[1]}.wav"
        if wav_path.exists() and not args.force:
            action = input(f"[{fx[0]}] exists — [Enter] keep  [r] re-record  [s] skip  [q] quit ").strip().lower()
            if action == "q":
                break
            if action in ("", "s"):
                continue
        if not _record_one(recorder, fx):
            break
    return cmd_status(args)


def cmd_annotate(args) -> int:
    wavs = sorted(FIXTURE_DIR.glob("*.wav"))
    if not wavs:
        print(f"no WAVs in {FIXTURE_DIR}")
        return 1
    done = 0
    for wav in wavs:
        json_path = wav.with_suffix(".json")
        if json_path.exists() and not args.force:
            continue
        payload = _annotate_file(wav)
        if payload is None:
            print("omnivad not available — run this in the moonlight-v2 venv "
                  "(/opt/starlight-venvs/moonlight-v2/bin/python)")
            return 1
        _write_json(wav, payload)
        done += 1
        if payload["onset_ms"] is None:
            print(f"  !! {wav.name}: no speech detected by VAD")
        else:
            print(f"  {wav.name}: onset={payload['onset_ms']}ms "
                  f"last_voiced={payload['last_voiced_ms']}ms")
    print(f"annotated {done} file(s)")
    return 0


def cmd_status(args) -> int:
    print()
    print(f"{'fixture':<32} {'wav':>4} {'txt':>4} {'json':>5}  onset_ms  last_voiced_ms")
    for fid, slug, _text, _d in FIXTURES:
        base = FIXTURE_DIR / f"{fid}_{slug}"
        wav = base.with_suffix(".wav")
        txt = base.with_suffix(".txt")
        js = base.with_suffix(".json")
        onset = last = ""
        if js.exists():
            try:
                d = json.loads(js.read_text())
                onset = str(d.get("onset_ms"))
                last = str(d.get("last_voiced_ms"))
            except Exception:
                pass
        print(f"{fid}_{slug:<28} {'yes' if wav.exists() else '-':>4} "
              f"{'yes' if txt.exists() else '-':>4} {'yes' if js.exists() else '-':>5}  "
              f"{onset:>8}  {last:>14}")
    pankaj = FIXTURE_DIR / "pankaj-20s"
    print(f"{'pankaj-20s':<32} {'yes' if pankaj.with_suffix('.wav').exists() else '-':>4} "
          f"{'yes' if pankaj.with_suffix('.txt').exists() else '-':>4} "
          f"{'draft' if pankaj.with_suffix('.txt.draft').exists() else ('yes' if pankaj.with_suffix('.txt').exists() else '-'):>5}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd")
    p_rec = sub.add_parser("record", help="record fixtures (default)")
    p_rec.add_argument("ids", nargs="*", help="fixture ids, e.g. 01 06 fp2 (default: all)")
    p_rec.add_argument("--force", action="store_true", help="re-record existing WAVs")
    p_ann = sub.add_parser("annotate", help="write NN_slug.json VAD timing for WAVs")
    p_ann.add_argument("--force", action="store_true", help="re-annotate existing JSONs")
    sub.add_parser("status", help="show which fixture files exist")
    args = parser.parse_args()
    if args.cmd in (None, "record"):
        if not hasattr(args, "ids"):
            args.ids, args.force = [], False
        return cmd_record(args)
    if args.cmd == "annotate":
        return cmd_annotate(args)
    return cmd_status(args)


if __name__ == "__main__":
    sys.exit(main())
