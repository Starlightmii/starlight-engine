#!/usr/bin/env python3
"""Voice assistant memory (spec §17) — durable prefs, NOT raw transcripts.

Stores compact key-value prefs (wake word, voice preference, common commands,
trusted tools, recurring workflows, stable facts the user wants remembered).
Summaries go to the Starlight Memories vault; the JSON is the fast local store.

Commands:
  get <key>            print value
  set <key> <value>    set a pref (creates file on first use)
  list                 dump all prefs
  del <key>            remove a pref
  note <text>          append a durable fact to the vault Notes file

Store: ~/.hermes/voice/memory.json
Vault: ~/Documents/Starlight Memories/Wiki/Projects/local-realtime-voice-assistant.md
"""

import json
import os
import subprocess
import sys
import time

MEMORY_FILE = os.path.expanduser("~/.hermes/voice/memory.json")
VAULT_PROJECT = os.path.expanduser("~/Documents/Starlight Memories/Wiki/Projects/local-realtime-voice-assistant.md")

DEFAULTS = {
    "wake_word": "hey moonlight",
    "tts_voice": "qiqi",
    "asr_langs": ["auto", "en-US", "hi-IN"],
    "vad_enter": 0.60,
    "vad_exit": 0.30,
    "speaker_threshold": 0.55,
    "sensitive_verify": True,
    "backchannels": True,
}


def _load():
    if os.path.exists(MEMORY_FILE):
        try:
            with open(MEMORY_FILE) as f:
                return json.load(f)
        except Exception:
            pass
    return dict(DEFAULTS)


def _save(mem):
    os.makedirs(os.path.dirname(MEMORY_FILE), exist_ok=True)
    with open(MEMORY_FILE, "w") as f:
        json.dump(mem, f, indent=2, ensure_ascii=False)


def cmd_get(key):
    mem = _load()
    if key in mem:
        print(json.dumps({key: mem[key]}, ensure_ascii=False))
    else:
        print(f"key not set: {key}")
        return 1
    return 0


def cmd_set(key, value):
    mem = _load()
    try:
        mem[key] = json.loads(value)
    except Exception:
        mem[key] = value
    _save(mem)
    print(json.dumps({key: mem[key]}, ensure_ascii=False))


def cmd_list():
    mem = _load()
    print(json.dumps(mem, indent=2, ensure_ascii=False))


def cmd_del(key):
    mem = _load()
    if key in mem:
        del mem[key]
        _save(mem)
        print(f"deleted {key}")
    else:
        print(f"key not set: {key}")
        return 1
    return 0


def cmd_note(text):
    """Append a durable fact to the vault project note (summaries, not raw logs)."""
    if not os.path.isdir(os.path.dirname(VAULT_PROJECT)):
        print("vault not found — note skipped", file=sys.stderr)
        return 0
    ts = time.strftime("%Y-%m-%d %H:%M")
    line = f"- {ts} — {text.strip()}"
    with open(VAULT_PROJECT, "a") as f:
        f.write(line + "\n")
    print(f"note appended: {line}")
    return 0


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    cmd = sys.argv[1]
    if cmd == "get" and len(sys.argv) == 3:
        return cmd_get(sys.argv[2])
    if cmd == "set" and len(sys.argv) == 4:
        return cmd_set(sys.argv[2], sys.argv[3])
    if cmd == "list":
        return cmd_list()
    if cmd == "del" and len(sys.argv) == 3:
        return cmd_del(sys.argv[2])
    if cmd == "note":
        return cmd_note(" ".join(sys.argv[2:]))
    print(__doc__)
    return 1


if __name__ == '__main__':
    sys.exit(main())
