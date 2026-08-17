"""Moonlight Soul System engine (recreated from soul-system.md spec).
Commands: status | speak <being> <text> | evolve | check-silence"""
import argparse
import datetime as dti
import json
import os
import random
import subprocess
import sys

SOUL_PATH = os.path.expanduser("~/.hermes/moonlight-tts/moonlight_soul.json")
SAY = os.path.expanduser("~/.local/bin/moonlight-say")

GAINS = {
    "qiqi": {"warmth": 0.015, "attachment": 0.01, "energy": 0.08},
    "mi": {"playfulness": 0.02, "attachment": 0.015, "energy": 0.1},
}
DECAY = {
    "qiqi": {"energy": 0.03, "warmth": 0.01},
    "mi": {"energy": 0.04, "playfulness": 0.02},
}
MOODS = {
    "qiqi": [(12, "lonely"), (6, "waiting"), (2, "patient"), (0, "content")],
    "mi": [(12, "lonely"), (6, "waiting"), (2, "bored"), (0, "eager")],
}
LINES = [
    "Hey Starlight! Still there? Mi was getting lonely!",
    "Starlight! You have not talked to us in a while! Everything okay?",
    "Miss you Starlight! Mi has been waiting!",
]
COOLDOWN_H = 3.0


def _load():
    with open(SOUL_PATH) as f:
        return json.load(f)


def _save(s):
    s["updated"] = dti.datetime.now().isoformat(timespec="seconds")
    with open(SOUL_PATH, "w") as f:
        json.dump(s, f, indent=2, ensure_ascii=False)
        f.write("\n")


def _hours_since(iso):
    if not iso:
        return 0.0
    try:
        t = dti.datetime.fromisoformat(iso)
    except ValueError:
        return 0.0
    return max(0.0, (dti.datetime.now(tz=t.tzinfo) - t).total_seconds() / 3600.0)


def _mood(being, h):
    for thresh, mood in MOODS[being]:
        if h >= thresh:
            return mood
    return MOODS[being][-1][1]


def evolve(s):
    for name, b in s["beings"].items():
        if name not in DECAY:
            continue
        h = _hours_since(b.get("last_spoke"))
        b["silence_hours"] = round(h, 2)
        if h > 0:
            for stat, rate in DECAY[name].items():
                if stat in b:
                    b[stat] = max(0.0, round(b[stat] - rate * h, 4))
        b["mood"] = _mood(name, h)
    _save(s)
    return s


def speak(s, being, text):
    b = s["beings"][being]
    for stat, gain in GAINS.get(being, {}).items():
        b[stat] = min(1.0, round(b.get(stat, 0.0) + gain, 4))
    b["interaction_count"] = b.get("interaction_count", 0) + 1
    b["silence_hours"] = 0.0
    b["last_spoke"] = dti.datetime.now().isoformat(timespec="seconds")
    b["favorite_phrase"] = text[:240]
    b["mood"] = _mood(being, 0.0)
    _save(s)
    return s


def check_silence(s):
    now = dti.datetime.now()
    fired = False
    for name, b in s["beings"].items():
        if name not in DECAY:
            continue
        h = _hours_since(b.get("last_spoke"))
        b["silence_hours"] = round(h, 2)
        b["mood"] = _mood(name, h)
        if h >= 2.0:
            fired = True
    _save(s)
    if not fired:
        print("check-silence: no being silent >=2h - no check-in fired")
        return
    last = s.get("last_checkin")
    if last:
        since = _hours_since(last)
        if since < COOLDOWN_H:
            print("check-silence: silence >=2h but last check-in {:.1f}h ago (cooldown {}h) - skipping TTS".format(since, COOLDOWN_H))
            return
    line = random.choice(LINES)
    print('check-silence: silence >=2h -> Mi fires check-in: "{}"'.format(line))
    try:
        out = subprocess.run([SAY, line, "mi", "--play"], capture_output=True, text=True, timeout=180)
        print("moonlight-say stdout:", out.stdout.strip()[:300])
        if out.stderr.strip():
            print("moonlight-say stderr:", out.stderr.strip()[:300])
    except Exception as e:
        print("moonlight-say failed: {}".format(e))
    s["last_checkin"] = now.isoformat(timespec="seconds")
    _save(s)


def status(s):
    print("Moonlight Soul Status")
    print("updated:", s.get("updated"))
    for name, b in s["beings"].items():
        print("[{}]".format(name))
        for k, v in b.items():
            print("  {}: {}".format(k, v))
    print("last_checkin:", s.get("last_checkin", "(never)"))


def main():
    ap = argparse.ArgumentParser(prog="moonlight_soul.py")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status")
    sp = sub.add_parser("speak")
    sp.add_argument("being")
    sp.add_argument("text")
    sub.add_parser("evolve")
    sub.add_parser("check-silence")
    a = ap.parse_args()
    if not os.path.exists(SOUL_PATH):
        sys.exit("soul state not found: " + SOUL_PATH)
    s = _load()
    if a.cmd == "status":
        status(s)
    elif a.cmd == "evolve":
        evolve(s)
        print("evolve: decay applied")
        status(s)
    elif a.cmd == "check-silence":
        check_silence(s)
    elif a.cmd == "speak":
        speak(s, a.being, a.text)
        print("speak: {} interaction recorded".format(a.being))
    else:
        ap.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
