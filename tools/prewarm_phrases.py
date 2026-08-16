#!/usr/bin/env python3
"""P4 PHRASE CACHE — pre-render 20 common replies per voice into the TTS
server's synth_cache (hash-keyed sha1(voice|text)), so first real use is 0ms.

Seeds = the deterministic fast_reply bank + wake acks (the exact strings the
engine replays for small-talk / wake). Pre-render via /say play=false
(synthesize + cache, no speakers). Then PROVE hash-match → cache_hit on a
second call and measure the hit latency.

Also writes a manifest to data/audio_cache/phrases/ for spec visibility.
"""
import sys, os, json, time, urllib.request

sys.path.insert(0, "/home/starlight/Projects/starlight/engines/voice")
from fast_reply import REPLY_BANK

TTS = "http://127.0.0.1:9880"
PERSONA_VOICES = {"moonlight": "qiqi", "zero_two": "mi"}

# Wake acks (voice_loop._speak_fallback_ack)
WAKE_ACKS = {
    "moonlight": ["Yes, Starlight?", "I'm here.", "Haan? I'm listening.", "Yes? Tell me."],
    "zero_two": ["Darling~?", "Yes, my darling?", "I'm here, darling~", "Hmm? What is it, darling?"],
}

def collect(persona):
    """20 fixed replies for a persona: fast_reply bank + wake acks."""
    out = []
    for intent, spec in REPLY_BANK.items():
        for r in spec["replies"].get(persona, []):
            if r not in out:
                out.append(r)
    for r in WAKE_ACKS.get(persona, []):
        if r not in out:
            out.append(r)
    return out[:20]

def say(text, voice, play=False):
    payload = json.dumps({"text": text, "voice": voice, "streaming_mode": False,
                          "play": play, "turn_id": None}).encode()
    req = urllib.request.Request(f"{TTS}/say", data=payload,
                                 headers={"Content-Type": "application/json"}, method="POST")
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=60) as resp:
        d = json.loads(resp.read())
    d["_wall_ms"] = round((time.time() - t0) * 1000)
    return d

def main():
    manifest = {"generated": time.strftime("%Y-%m-%d %H:%M:%S"), "voices": {}}
    for persona, voice in PERSONA_VOICES.items():
        phrases = collect(persona)
        print(f"\n=== {persona} -> voice '{voice}' : {len(phrases)} phrases ===")
        entries = []
        for i, text in enumerate(phrases, 1):
            try:
                r = say(text, voice, play=False)
                hit = r.get("cache_hit")
                print(f"  [{i:2d}] cache_hit={hit} synth={r.get('synth_time_s')}s wall={r.get('_wall_ms')}ms :: {text[:44]!r}")
                entries.append({"text": text, "voice": voice,
                                "cache_hit": hit, "synth_time_s": r.get("synth_time_s")})
            except Exception as e:
                print(f"  [{i:2d}] FAILED: {e} :: {text[:44]!r}")
                entries.append({"text": text, "voice": voice, "error": str(e)})
        manifest["voices"][persona] = {"voice": voice, "count": len(phrases), "phrases": entries}

    # Prove hash-match → 0ms on a SECOND call (should be cache_hit=True, fast)
    print("\n=== PROOF: second call must be cache_hit=True (0ms synth) ===")
    for persona, voice in PERSONA_VOICES.items():
        text = collect(persona)[0]
        r = say(text, voice, play=False)
        print(f"  {persona}/{voice}: cache_hit={r.get('cache_hit')} synth={r.get('synth_time_s')}s wall={r.get('_wall_ms')}ms :: {text[:40]!r}")
        manifest["voices"][persona]["proof_second_call"] = {
            "cache_hit": r.get("cache_hit"), "synth_time_s": r.get("synth_time_s"),
            "wall_ms": r.get("_wall_ms")}

    # Write manifest for spec visibility
    out_dir = "/home/starlight/Projects/starlight/data/audio_cache/phrases"
    os.makedirs(out_dir, exist_ok=True)
    mpath = os.path.join(out_dir, "manifest.json")
    with open(mpath, "w") as f:
        json.dump(manifest, f, indent=2)
    print(f"\nmanifest -> {mpath}")

if __name__ == "__main__":
    main()
