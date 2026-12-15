#!/usr/bin/env python3
"""P1 turn-latency bench: drive the REAL voice pipeline with synthetic clips.

Each clip = wake word wav + 0.4 s silence + command speech + 1.5 s silence,
fed to main.VoicePipeline._loop through a fake mic (real VAD, wake, live ASR
service, speaker verify, voice loop incl. real LLM + TTS). Per-turn marks come
from engines/voice/turn_trace (ASR_TURN_TRACE=1, default).

NOTE: this plays real TTS audio (and presence acks) on this machine.

Run (from repo root):
  ASR_BACKEND=service /opt/starlight-venvs/moonlight-v2/bin/python \
      tools/turn_latency_bench.py --turns 10
Outputs the p50/p95 stage table and writes /tmp/opencode/turn_bench.json.
"""
import argparse
import json
import os
import queue
import statistics
import sys
import threading
import time

import numpy as np

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VOICE = os.path.join(BASE, "engines", "voice")
sys.path.insert(0, VOICE)
os.chdir(VOICE)
os.environ.setdefault("ASR_BACKEND", "service")

# Capture turn traces BEFORE main.py binds end_turn (from-import snapshot).
sys.path.insert(0, VOICE)
import turn_trace  # noqa: E402

_TRACES: list[dict] = []
_orig_end_turn = turn_trace.end_turn


def _capturing_end_turn(extra=None):
    payload = _orig_end_turn(extra)
    if payload:
        _TRACES.append(payload)
    return payload


turn_trace.end_turn = _capturing_end_turn

from scipy.io import wavfile  # noqa: E402
from main import VoicePipeline, CONFIG  # noqa: E402

CHUNK_SAMPLES = int(16000 * CONFIG["audio"]["chunk_ms"] / 1000)
STAGES = (
    "last_voiced_sample->vad_endpoint",
    "vad_endpoint->input_commit",
    "input_commit->transcript_final",
    "transcript_final->llm_request_sent",
    "llm_request_sent->llm_first_token",
    "llm_first_token->tts_first_audio_out",
)
MARKS = (
    "last_voiced_sample",
    "vad_endpoint",
    "input_commit",
    "transcript_final",
    "llm_request_sent",
    "llm_first_token",
    "tts_first_audio_out",
)


class FakeCapture:
    """Mic stand-in: returns queued 80 ms chunks at real-time pace; silence when
    the feeder is starved (the pipeline never blocks)."""

    def __init__(self):
        self.q: "queue.Queue" = queue.Queue()
        self.done = threading.Event()

    def feed(self, samples_int16):
        self.q.put(np.asarray(samples_int16, dtype=np.int16))

    def read_chunk(self):
        buf = np.zeros(0, dtype=np.int16)
        deadline = time.monotonic() + 0.5
        while buf.size < CHUNK_SAMPLES:
            try:
                buf = np.concatenate([buf, self.q.get_nowait()])
            except queue.Empty:
                if self.done.is_set() or time.monotonic() > deadline:
                    rem = CHUNK_SAMPLES - buf.size
                    buf = np.concatenate([buf, np.zeros(rem, dtype=np.int16)])
                else:
                    time.sleep(0.005)
        chunk, rest = buf[:CHUNK_SAMPLES], buf[CHUNK_SAMPLES:]
        if rest.size:
            self.q.put(rest)
        rms = float(np.sqrt(np.mean((chunk.astype(np.float32) / 32768.0) ** 2)))
        time.sleep(len(chunk) / 16000.0)  # real-time pace
        return chunk, rms


def load_wav_int16(path):
    sr, data = wavfile.read(path)
    if sr != 16000:
        raise SystemExit(f"{path}: expected 16 kHz, got {sr}")
    if data.ndim > 1:
        data = data[:, 0]
    if data.dtype != np.int16:
        data = np.clip(data, -1.0, 1.0)
        data = (data * 32767).astype(np.int16)
    return data


def build_clip(wake, command, lead_s=0.4, tail_s=1.5):
    gap = np.zeros(int(lead_s * 16000), dtype=np.int16)
    tail = np.zeros(int(tail_s * 16000), dtype=np.int16)
    return np.concatenate([wake, gap, command, tail])


def pct(values, q):
    if not values:
        return None
    if len(values) == 1:
        return round(values[0], 1)
    return round(statistics.quantiles(values, n=100, method="inclusive")[q - 1], 1)


def settle(pipeline, cooldown, timeout_s=150.0):
    """Wait until the previous turn drained AND the conversation window
    (10 s after TTS stops) has lapsed, so the next wake word is honored."""
    window = max(getattr(pipeline, "conversation_window", 10.0), cooldown) + 0.5
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        idle = (not pipeline.post_wake and not pipeline.cmd_buf.is_recording
                and pipeline.capture.q.empty()
                and not pipeline.barge_in.is_playing)
        tts_age = time.time() - pipeline._tts_stop_time if pipeline._tts_stop_time else 1e9
        if idle and tts_age > window:
            return True
        time.sleep(0.25)
    return False


def run_turn(pipeline, wake, command, tail, timeout_s=120.0):
    """Feed wake (bursts), wait for WakeDetected, then command+tail; wait for
    the turn to finish. Returns True when the turn completed.

    After the wake fires, the wake threshold is raised out of reach for the
    remainder of the turn: pankaj-20s speech false-fires the tiny ONNX wake
    model every ~2 s, and a mid-turn re-wake restarts cmd_buf + clears trace
    marks. Bench-harness-only; production thresholds are restored after."""
    for i in range(0, len(wake), CHUNK_SAMPLES * 5):
        pipeline.capture.feed(wake[i:i + CHUNK_SAMPLES * 5])
        time.sleep(0.02)
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline and not pipeline.post_wake:
        time.sleep(0.1)
    if not pipeline.post_wake:
        return False
    saved = dict(pipeline.wake.threshold)
    pipeline.wake.threshold = {"moonlight": 9.9, "zero_two": 9.9}
    try:
        time.sleep(0.15)
        pipeline.capture.feed(np.concatenate([command, tail]))
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if not pipeline.cmd_buf.is_recording and not pipeline.post_wake:
                return True
            time.sleep(0.25)
        return False
    finally:
        pipeline.wake.threshold = saved


def summarize(traces):
    rows = {}
    for stage in STAGES:
        vals = [t["stages_ms"][stage] for t in traces if stage in t.get("stages_ms", {})]
        rows[stage] = {
            "n": len(vals),
            "p50": pct(vals, 50),
            "p95": pct(vals, 95),
        }
    missing = {m: sum(1 for t in traces if m not in t.get("marks_ms", {})) for m in MARKS}
    return {"turns": len(traces), "stages": rows, "missing_marks": missing}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--turns", type=int, default=10)
    ap.add_argument("--wake", default=os.path.join(VOICE, "data/wakewords/moonlight_16k.wav"))
    ap.add_argument("--wake-start", type=float, default=3.4,
                    help="wake word offset in --wake (moonlight_16k fires at 4.72s)")
    ap.add_argument("--wake-len", type=float, default=1.8)
    ap.add_argument("--command", default=os.path.join(BASE, "tests/asr_fixtures/pankaj-20s.wav"))
    ap.add_argument("--command-start", type=float, default=0.3)
    ap.add_argument("--command-len", type=float, default=5.0)
    ap.add_argument("--out", default="/tmp/opencode/turn_bench.json")
    args = ap.parse_args()

    wake = load_wav_int16(args.wake)
    ws, we = int(args.wake_start * 16000), int((args.wake_start + args.wake_len) * 16000)
    wake = wake[ws:we]
    cmd = load_wav_int16(args.command)
    a, b = int(args.command_start * 16000), int((args.command_start + args.command_len) * 16000)
    cmd = cmd[a:b]
    tail = np.zeros(int(1.5 * 16000), dtype=np.int16)
    print(f"[BENCH] clip: wake {len(wake)/16000:.1f}s + command {len(cmd)/16000:.1f}s "
          f"+ tail 1.5s; turns={args.turns}")

    pipeline = VoicePipeline()
    pipeline.vad.load()
    pipeline.wake.load_models()
    pipeline.verifier.load()
    pipeline.capture = FakeCapture()
    pipeline.running = True
    loop_thread = threading.Thread(target=pipeline._loop, daemon=True)
    loop_thread.start()

    cooldown = float(CONFIG["wake"].get("cooldown", 2.0))
    completed = 0
    for i in range(args.turns):
        if not settle(pipeline, cooldown):
            print(f"[BENCH] turn {i + 1}/{args.turns}: pipeline never settled, aborting")
            break
        n_before = len(_TRACES)
        t0 = time.monotonic()
        ok = run_turn(pipeline, wake, cmd, tail)
        traces = _TRACES[n_before:]
        completed += 1 if ok else 0
        print(f"[BENCH] turn {i + 1}/{args.turns}: done={ok} traces={len(traces)} "
              f"wall={time.monotonic() - t0:.1f}s")
        for tr in traces:
            print(f"        marks_ms={tr['marks_ms']} stages_ms={tr['stages_ms']}")
        time.sleep(cooldown + 0.5)

    pipeline.running = False
    pipeline.capture.done.set()
    time.sleep(0.5)

    summary = summarize(_TRACES)
    print("\n=== turn latency (ms, synthetic clips) ===")
    print(f"turns completed: {completed}/{args.turns}; turns with trace: {summary['turns']}")
    print(f"{'stage':<42} {'n':>3} {'p50':>8} {'p95':>8}")
    for stage, row in summary["stages"].items():
        print(f"{stage:<42} {row['n']:>3} {str(row['p50']):>8} {str(row['p95']):>8}")
    print(f"missing marks: {summary['missing_marks']}")

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as f:
        json.dump({"summary": summary, "traces": _TRACES}, f, indent=2)
    print(f"[BENCH] wrote {args.out}")
    sys.stdout.flush()
    # TTS/barge-in worker threads keep the process alive after the bench is
    # done (they poll the TTS server); force a clean exit for scripting use.
    os._exit(0)


if __name__ == "__main__":
    main()
