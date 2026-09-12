#!/usr/bin/env python3
"""Deep-dive: every chat turn in the last N hours -> did audio actually play?
Correlates ChatText(speak:true) events with tts_say_*/tts_done_* outcomes."""
import subprocess, re, sys, json, collections

since = sys.argv[1] if len(sys.argv) > 1 else "8 hours ago"
raw = subprocess.run(["journalctl", "--user", "-u", "starlight-voice-loop",
                      "--since", since, "--no-pager", "-o", "cat"],
                     capture_output=True, text=True).stdout.splitlines()

turns = []          # ordered events relevant to chat/speak
fails = collections.Counter()
for ln in raw:
    if "EVENT: ChatText" in ln:
        try:
            d = json.loads(ln.split("EVENT: ChatText ", 1)[1])
            turns.append(("chat", d.get("text", "")[:30], d.get("speak")))
        except Exception:
            pass
    elif "[TIMELINE] " in ln and "tts_say_" in ln:
        turns.append(("say", re.sub(r'.*"text": "', "", ln)[:34], None))
    elif "[TIMELINE] " in ln and "tts_done_" in ln:
        status = "error" if '"status": "error"' in ln else ("cache" if "cache_hit\": true" in ln else "ok")
        turns.append(("done", status, None))
    m = re.search(r"\[TTS\] /say (\w+) (?:failed|HTTP (\d+))", ln)
    if m:
        fails[f"/say {m.group(1)} {m.group(2) or 'failed'}"] += 1
    if "preload failed" in ln: fails["preload 500"] += 1
    if "pocket" in ln.lower() and ("speaks via" in ln or "emergency" in ln): fails["pocket fallback"] += 1
    if "BARGE] TTS playback started" in ln: fails["PLAYBACK_START"] += 1

# turn-by-turn verdict: speak:true with no tts_say before next chat = SILENT
out, cur = [], None
for kind, v, sp in turns:
    if kind == "chat":
        if cur: out.append(cur)
        cur = {"ask": v, "speak": sp, "said": 0, "done": []}
    elif cur:
        if kind == "say": cur["said"] += 1
        elif kind == "done": cur["done"].append(v)
if cur: out.append(cur)

spoken = [t for t in out if t["speak"]]
silent = [t for t in spoken if t["said"] == 0]
errored = [t for t in spoken if "error" in t["done"]]
print(f"chat turns: {len(out)} | speak:true {len(spoken)} | silent(no /say) {len(silent)} | errored /say {len(errored)}")
for t in out:
    if t["speak"]:
        flag = "SILENT" if t["said"] == 0 else ("ERROR" if "error" in t["done"] else "ok")
        print(f"  [{flag:>5}] \"{t['ask']}\" said={t['said']} {t['done']}")
print("failure modes:", dict(fails))
