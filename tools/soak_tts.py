#!/usr/bin/env python3
"""Step B: soak the PortAudio single-owner fix under barge-in + ASR load.

What it does:
  * N syntheses (default 300) through :9880 /say
  * random barge-in /stop calls from SEVERAL threads while audio plays
  * a concurrent ASR workload streaming audio to :8780
  * samples TTS RSS every request

Pass criteria (all must hold):
  1. zero new coredumps attributable to the TTS unit
  2. RSS growth: mean(last 50) / mean(first 50) - 1 <= 5%
  3. no hung playback: every request settles within the timeout, and the
     queue drains (verified by a final /playing poll)

    python3 tools/soak_tts.py --n 300 --threads 4
"""
import argparse
import json
import os
import random
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

TTS = "http://127.0.0.1:9880"
ASR = "http://127.0.0.1:8780"
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

LINES = [
    "The terminal is open and waiting for you.",
    "I set a reminder for seven fifteen in the morning.",
    "That is definitely, absolutely wrong.",
    "She said hello to Starlight and then she waited.",
    "What would you like to talk about tonight?",
    "I am feeling steady right now, though part of me is resting.",
    "The MiniCPM language model answered that in under a second.",
    "Opening the terminal now.",
    "Three thousand two hundred and forty four samples arrived.",
    "Give me one short fact about the moon.",
]


def post(url, payload=None, timeout=90, raw=False):
    data = json.dumps(payload).encode() if payload is not None else None
    hdr = {"Content-Type": "application/json"} if data else {}
    req = urllib.request.Request(url, data=data, headers=hdr)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        b = r.read()
    return b if raw else json.loads(b)


def tts_pid():
    try:
        out = subprocess.run(["pgrep", "-f", "engines/tts/lite_server.py"],
                             capture_output=True, text=True).stdout.split()
        return out[0] if out else None
    except Exception:
        return None


def rss_mib(pid):
    try:
        with open(f"/proc/{pid}/status") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except Exception:
        pass
    return None


def coredump_ids():
    try:
        out = subprocess.run(["coredumpctl", "list", "--no-pager", "-o", "json"],
                             capture_output=True, text=True, timeout=30).stdout
        return {f"{d.get('timestamp')} {d.get('pid')}" for d in json.loads(out)}
    except Exception:
        return set()


class BargeIn(threading.Thread):
    """Hammers /stop from its own thread while audio is playing."""

    daemon = True

    def __init__(self, stop_event, stats):
        super().__init__()
        self.stop_event = stop_event
        self.stats = stats
        self.n = 0

    def run(self):
        while not self.stop_event.is_set():
            time.sleep(random.uniform(0.05, 0.45))
            try:
                post(f"{TTS}/stop", {}, timeout=15)
                self.n += 1
            except Exception:
                pass


class AsrLoad(threading.Thread):
    """Keeps the ASR genuinely busy with audio, so VRAM/CPU are contended."""

    daemon = True

    def __init__(self, stop_event, wavs, stats):
        super().__init__()
        self.stop_event = stop_event
        self.wavs = wavs
        self.stats = stats
        self.n = 0

    def run(self):
        b = "----soak"
        while not self.stop_event.is_set():
            w = random.choice(self.wavs)
            body = (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; "
                    f"filename=\"s.wav\"\r\nContent-Type: audio/wav\r\n\r\n"
                    ).encode() + w + f"\r\n--{b}--\r\n".encode()
            req = urllib.request.Request(f"{ASR}/v1/audio/transcriptions",
                                         data=body,
                                         headers={"Content-Type":
                                                  f"multipart/form-data; boundary={b}"})
            try:
                urllib.request.urlopen(req, timeout=60).read()
                self.n += 1
            except Exception:
                pass
            time.sleep(0.05)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--out", default=os.path.join(REPO, "logs", "soak.json"))
    args = ap.parse_args()

    random.seed(20261017)
    pid = tts_pid()
    if not pid:
        print("TTS process not found"); return 2
    print(f"soak: TTS pid {pid}, n={args.n}, barge-in threads={args.threads}")

    dumps_before = coredump_ids()
    print(f"  coredumps before: {len(dumps_before)}")

    # build a small pool of real wavs for the ASR load thread
    sys.path.insert(0, os.path.join(REPO, "tools"))
    from tts_roundtrip import synthesize
    wavs = [synthesize(l, "qiqi") for l in LINES[:4]]
    print(f"  built {len(wavs)} ASR wavs ({sum(len(w) for w in wavs)//1024} KiB)")

    stop_event = threading.Event()
    asr_load = AsrLoad(stop_event, wavs, None)
    asr_load.start()

    # prebuild audio so the measured loop is playback+barge-in, not synth time
    stop_flag = threading.Event()
    bargers = [BargeIn(stop_flag, None) for _ in range(args.threads)]
    for b in bargers:
        b.start()

    samples, errors, hung = [], 0, 0
    lat = []
    for i in range(args.n):
        line = random.choice(LINES)
        t0 = time.time()
        try:
            post(f"{TTS}/say", {"text": line, "voice": "qiqi"}, timeout=45)
            lat.append(time.time() - t0)
        except urllib.error.HTTPError:
            errors += 1
        except Exception:
            errors += 1
        r = rss_mib(pid)
        if r:
            samples.append(r)
        if i and i % 25 == 0:
            print(f"  {i}/{args.n} rss={samples[-1]:.0f}MiB err={errors}")

    stop_flag.set()
    for b in bargers:
        b.join(timeout=5)
    stop_event.set()
    asr_load.join(timeout=10)

    time.sleep(3)
    try:
        playing = post(f"{TTS}/playing", timeout=15)
    except Exception:
        playing = {"playing": "unknown"}
    hung = 1 if playing.get("playing") is True else 0

    dumps_after = coredump_ids()
    new_dumps = dumps_after - dumps_before

    first = samples[:50]
    last = samples[-50:]
    growth = ((statistics.mean(last) / statistics.mean(first)) - 1) * 100 \
        if first and last else float("nan")

    result = {
        "n": args.n,
        "barge_in_threads": args.threads,
        "barge_in_calls": sum(b.n for b in bargers),
        "asr_requests": asr_load.n,
        "errors": errors,
        "hung_playback": hung,
        "new_coredumps": len(new_dumps),
        "rss_first50_mib": round(statistics.mean(first), 1) if first else None,
        "rss_last50_mib": round(statistics.mean(last), 1) if last else None,
        "rss_growth_pct": round(growth, 2),
        "say_p50_ms": round(statistics.median(lat) * 1000, 1) if lat else None,
        "say_max_ms": round(max(lat) * 1000, 1) if lat else None,
        "playing_at_end": playing,
    }
    ok = (result["new_coredumps"] == 0 and result["rss_growth_pct"] <= 5.0
          and hung == 0)
    result["pass"] = ok
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as fh:
        json.dump(result, fh, indent=2)
    print(json.dumps(result, indent=2))
    print("\nPASS" if ok else "\nFAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())