#!/usr/bin/env python3
"""Step A: end-to-end voice latency with a virtual microphone.

Creates a PipeWire null sink + virtual source, points the voice loop's capture
at it (STARLIGHT_MIC_PREF), plays ground-truthed WAVs into it with paplay,
and measures per turn:

    VAD-off (gate closes) -> ASR final -> LLM first token -> TTS first audio

Reported: p50 / p95 of (end of speech -> first TTS audio).

The key timestamps come from the voice loop's own event ring (:events on
:8760) so we do not re-implement the pipeline's notion of "done"; this tool
only supplies audio and collects the result.

    python3 tools/e2e_voice_test.py --n 20
    python3 tools/e2e_voice_test.py --n 20 --keep-sink
"""
import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOOP = "http://127.0.0.1:8760"
TTS = "http://127.0.0.1:9880"
MIC_PREF = "/tmp/starlight_mic_device.json"
SINK = "starlight_e2e"

TRUTH = [
    "Open the terminal now.",
    "What time is it?",
    "That is definitely wrong.",
    "Could you please open the door?",
    "The weather will be pleasant this afternoon.",
    "Set a reminder for seven fifteen.",
    "Ask Starlight whether the build finished.",
    "Load the MiniCPM model on the server.",
    "Restart Parakeet and then start llama.cpp.",
    "She was reading a book beside the window.",
    "Please remember to lock the back gate.",
    "We should leave before the traffic gets heavy.",
    "Give me one short fact about the moon.",
    "Tell me something interesting please.",
    "That is a lovely idea thank you.",
    "Would you like another cup of tea?",
    "It has been a long and difficult week.",
    "The kitchen smells wonderful this evening.",
    "I am feeling steady right now.",
    "Moonlight what can you do?",
]


def sh(cmd, timeout=60):
    return subprocess.run(cmd, shell=True, capture_output=True,
                          text=True, timeout=timeout).stdout.strip()


def http(url, payload=None, timeout=20, raw=False):
    data = json.dumps(payload).encode() if payload is not None else None
    hdr = {"Content-Type": "application/json"} if data else {}
    req = urllib.request.Request(url, data=data, headers=hdr)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        b = r.read()
    return b if raw else json.loads(b)


# ── PipeWire plumbing ──────────────────────────────────────────────────────
def make_sink():
    """null sink + a virtual source fed by its monitor."""
    sh("pactl unload-module module-null-sink 2>/dev/null || true")
    out = sh(f"pactl load-module module-null-sink sink_name={SINK} "
             f"sink_properties=device.description={SINK}_sink")
    if not out.strip():
        raise RuntimeError("could not load module-null-sink")
    time.sleep(1.0)
    return out.strip()


def source_for_sink():
    """Find the monitor source name of our null sink."""
    txt = sh("pactl list short sources")
    for line in txt.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and f"{SINK}_sink.monitor" in parts[0]:
            return parts[0]
    # fall back: list by description
    txt2 = sh("pactl list sources")
    m = re.search(r"Name:\s*(\S*%s\S*monitor)" % SINK, txt2)
    return m.group(1) if m else None


def point_loop_at_source(src_name):
    """Persist the mic preference in the format mic_capture actually reads.

    mic_capture.load_pref() (mic_capture.py:142) reads json key "device",
    whose value is 'analog' | 'bluetooth' | <sounddevice index>, and
    _resolve_pref() maps it to a device. The first version of this script
    wrote {"name":..., "idx":...}, which is silently ignored - hence 0 turns
    captured.

    Indices shift when devices appear, so enumerate AFTER the sink exists.
    """
    import sounddevice as sd
    idx = None
    # PortAudio exposes the null SINK itself as a capture device (verified:
    # loading module-null-sink dbg_sink adds an input named "dbg_sink").
    # Matching the monitor source name picked the WRONG device entirely -
    # index 14, which was Firefox. Match the sink name we created.
    needle = SINK.lower()
    for d in sd.query_devices():
        if d["max_input_channels"] <= 0:
            continue
        if needle in str(d.get("name", "")).lower():
            idx = d["index"]
            break
    with open(MIC_PREF, "w") as fh:
        json.dump({"device": idx}, fh)
    return idx


def unload_sink():
    sh(f"pactl unload-module module-null-sink 2>/dev/null || true")


# ── per-turn measurement ───────────────────────────────────────────────────
def wait_for_turn(marker_before, timeout=40):
    """Wait for a VoiceLoopComplete newer than marker_before.

    Returns the parsed event, or None.
    """
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            evs = http(f"{LOOP}/events").get("events", [])
        except Exception:
            time.sleep(0.4)
            continue
        for e in reversed(evs):
            if e.get("event") != "VoiceLoopComplete":
                continue
            ts = e.get("timestamp") or 0
            if ts > marker_before:
                return e
        time.sleep(0.3)
    return None


def last_ts():
    try:
        evs = http(f"{LOOP}/events").get("events", [])
    except Exception:
        return 0.0
    return max((e.get("timestamp") or 0) for e in evs) if evs else 0.0


def play(path):
    subprocess.run(["paplay", path], capture_output=True, timeout=60)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--keep-sink", action="store_true")
    args = ap.parse_args()

    if not shutil.which("paplay"):
        print("paplay missing"); return 2

    print("loading PipeWire null sink...")
    make_sink()
    src = source_for_sink()
    print(f"  virtual source: {src}")
    if not src:
        unload_sink()
        print("could not find the sink monitor source")
        return 2

    idx = point_loop_at_source(src)
    print(f"  mic pref -> device {idx} ({MIC_PREF})")
    if idx is None:
        print("  could not map the sink monitor to a sounddevice index")
        unload_sink()
        return 2

    # build the clips (synthesised so they are ground-truthed AND clean)
    sys.path.insert(0, os.path.join(REPO, "tools"))
    from tts_roundtrip import synthesize
    import numpy as np, io, wave
    os.makedirs("/tmp/e2e_wavs", exist_ok=True)
    clips = []
    for i, text in enumerate(TRUTH[:args.n]):
        wav = synthesize(text, "qiqi")
        w = wave.open(io.BytesIO(wav))
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        ch = w.getnchannels()
        if ch > 1:
            data = data.reshape(-1, ch).mean(axis=1).astype(np.int16)
        p = f"/tmp/e2e_wavs/{i:02d}.wav"
        with wave.open(p, "wb") as fw:
            fw.setnchannels(1); fw.setsampwidth(2); fw.setframerate(w.getframerate())
            fw.writeframes(data.tobytes())
        clips.append((p, text, len(data) / w.getframerate()))

    print(f"  {len(clips)} clips built; restarting the loop onto the virtual mic")
    os.environ["STARLIGHT_MIC_PREF"] = MIC_PREF
    subprocess.run(["systemctl", "--user", "restart",
                    "starlight-voice-loop.service"], capture_output=True)
    time.sleep(18)

    rows = []
    try:
        for i, (path, text, dur) in enumerate(clips):
            before = last_ts()
            # wake first, else the transcript is dropped by the wake gate
            wake = f"/tmp/e2e_wavs/wake_{i:02d}.wav"
            if not os.path.exists(wake):
                ww = synthesize("moonlight", "qiqi")
                with wave.open(wake, "wb") as fw:
                    import io as _io
                    w2 = wave.open(_io.BytesIO(ww))
                    d2 = np.frombuffer(w2.readframes(w2.getnframes()), dtype=np.int16)
                    if w2.getnchannels() > 1:
                        d2 = d2.reshape(-1, w2.getnchannels()).mean(axis=1).astype(np.int16)
                    fw.setnchannels(1); fw.setsampwidth(2); fw.setframerate(w2.getframerate())
                    fw.writeframes(d2.tobytes())
            play(wake)
            time.sleep(2.0)
            before = last_ts()
            t_speech_end = time.time()
            play(path)
            ev = wait_for_turn(before, timeout=45)
            if ev is None:
                print(f"  {i+1:2}/{len(clips)}  no turn (wake or gate rejected)")
                rows.append({"text": text, "turn_ms": None})
                continue
            sm = ev.get("stage_ms") or {}
            turn = sm.get("turn_latency_ms")
            rows.append({
                "text": text,
                "transcript": ev.get("transcript"),
                "response": (ev.get("response") or "")[:60],
                "turn_ms": turn,
                "asr_ms": sm.get("asr_ms"),
                "llm_ttft_ms": sm.get("llm_ttft_ms"),
                "tts_first_sentence_ms": sm.get("tts_first_sentence_ms"),
                "first_audio_out_ms": sm.get("first_audio_out_ms"),
            })
            print(f"  {i+1:2}/{len(clips)} turn={turn}ms "
                  f"asr={sm.get('asr_ms')} llm={sm.get('llm_ttft_ms')} "
                  f"| {text[:30]}")
            time.sleep(1.0)
    finally:
        if not args.keep_sink:
            unload_sink()
            try:
                os.unlink(MIC_PREF)
            except Exception:
                pass
            subprocess.run(["systemctl", "--user", "restart",
                            "starlight-voice-loop.service"], capture_output=True)

    good = [r["turn_ms"] for r in rows if r.get("turn_ms")]
    print(f"\n  end-of-speech -> first TTS audio, {len(good)}/{len(rows)} turns")
    if good:
        s = sorted(good)
        print(f"  p50 {statistics.median(s):.0f} ms   "
              f"p95 {s[max(0,int(len(s)*0.95)-1)]:.0f} ms   max {s[-1]:.0f} ms")
    with open(os.path.join(REPO, "logs", "e2e_voice.json"), "w") as fh:
        json.dump(rows, fh, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())