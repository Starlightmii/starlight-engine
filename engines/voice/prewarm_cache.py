"""Pre-warm the TTS synthesis cache with all fixed reply strings.

Synthesizes each fixed string once (play=false) so the server caches the audio.
After this, intent/fast/wake replies play INSTANTLY (cache hit skips GPT-SoVITS).
"""
import os, sys, json, time, urllib.request
os.environ.pop("PYTHONPATH", None)
V = "/home/starlight/Projects/starlight-engine/engines/voice"
sys.path.insert(0, V)

# Collect all fixed reply strings
from fast_reply import REPLY_BANK

fixed = set()
# fast_reply strings (both personas)
for intent, spec in REPLY_BANK.items():
    for persona, replies in spec["replies"].items():
        if persona == "mi":
            continue  # mi is Pocket-only (lola) — no GPT-SoVITS cache entries
        voice = "qiqi" if persona == "moonlight" else "zero_two"
        for r in replies:
            fixed.add((r, voice))

# intent_router fixed acks (the _ack strings) — hardcoded from the router
INTENT_ACKS = {
    "zero_two": [  # zero_two owns the Hu Tao ckpt now
        "Paused it, darling~.", "Nothing's playing, darling.",
        "Back on, darling~!", "Nothing to resume~.",
        "Skipping~!", "Couldn't skip, sorry~.",
        "Going back~!", "Couldn't go back~.",
        "On it, darling~!", "Playback didn't start, sorry~.",
        "Opening file manager, darling~!", "Opening firefox, darling~!",
        "Opening terminal, darling~!", "Opening it, darling~!",
        "Couldn't open that~.", "Turning it up~!", "Turning it down~.",
        "Mute toggled~.", "Ooh, a real task! I've sent it to my agent, darling~ Give me a moment.",
    ],
    "qiqi": [  # moonlight
        "Paused.", "Nothing was playing.", "Resuming.", "Nothing to resume.",
        "Next track.", "Couldn't skip.", "Previous track.", "Couldn't go back.",
        "Playing.", "I couldn't start playback.",
        "Opening file manager.", "Opening firefox.", "Opening terminal.", "Opening it.",
        "Couldn't open that.", "Louder.", "Quieter.", "Toggled mute.",
        "On it. I've handed that to my agent — I'll have an answer soon.",
    ],
}
for voice, acks in INTENT_ACKS.items():
    for a in acks:
        fixed.add((a, voice))

# Wake-only acks (from voice_loop _wake_only_ack)
WAKE_ACKS = {
    "zero_two": ["Darling~?", "Yes, darling?", "I'm here, darling~.", "Hmm? What is it, darling?"],
    "qiqi": ["Yes, Starlight?", "I'm listening.", "Haan? I'm here.", "Yes? Tell me."],
}
for voice, acks in WAKE_ACKS.items():
    for a in acks:
        fixed.add((a, voice))

print(f"Pre-warming {len(fixed)} fixed strings...")
ok = hit = 0
t_start = time.time()
for i, (text, voice) in enumerate(sorted(fixed)):
    payload = {"text": text, "voice": voice, "play": False, "file": False}
    req = urllib.request.Request("http://127.0.0.1:9880/say",
        data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            d = json.loads(r.read())
        if d.get("cache_hit"):
            hit += 1
        else:
            ok += 1
        if (i+1) % 10 == 0:
            print(f"  {i+1}/{len(fixed)} done ({time.time()-t_start:.0f}s)")
    except Exception as e:
        print(f"  ERR '{text[:30]}': {e}")

print(f"\nDone in {time.time()-t_start:.0f}s: {ok} synthesized+cached, {hit} already cached")
