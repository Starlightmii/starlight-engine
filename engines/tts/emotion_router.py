"""emotion_router — text -> emotion -> reference-clip routing for Moonlight TTS.
Zero deps, works offline on 6GB. Detection ladder:
  1. explicit [happy] [sad] [angry] [surprised] [fearful] [disgusted] [soft] [neutral] tag
  2. lexicon score (weighted cue words) with negation flip ("not happy")
  3. punctuation/casing cues (!!, ALLCAPS, ellipsis) as tie-breakers
No emotion wins above threshold -> None -> caller keeps the voice's default ref.
Refs come from ~/moonlight_voices/library/emotion_refs.json (built by make_refs.py
from emotion2vec-labeled dataset slices, duration-gated 3-10s).
ponytail: lexicon detector; upgrade path = swap detect() to a small text-emotion
model (e.g. distilroberta-zero-shot) if cue coverage proves too thin.
"""
import json, os, re

LIB = os.path.expanduser("~/moonlight_voices/library/emotion_refs.json")
_refs = None

def refs():
    global _refs
    if _refs is None:
        try: _refs = json.load(open(LIB))
        except Exception: _refs = {}
    return _refs

LEX = {
    "happy":      ["glad", "happy", "yay", "wonderful", "amazing", "excited", "love", "yay", "smile", "laugh", "great", "awesome", "best day", "proud"],
    "sad":        ["sad", "unfortunately", "lost", "miss", "lonely", "cry", "tears", "goodbye", "gone", "nobody", "empty", "sorry", "heart", "quiet", "alone"],
    "angry":      ["angry", "furious", "damn", "stupid", "idiot", "hate", "never mind", "how dare", "shut up", "annoying", "ugh you", "stop it"],
    "surprised":  ["wait", "really", "no way", "oh my", "whoa", "wow", "surprise", "can't believe", "actually", "suddenly", "out of nowhere"],
    "fearful":    ["scared", "afraid", "terrified", "worried", "dark", "creepy", "please no", "something is", "gets closer", "nervous", "afraid of"],
    "disgusted":  ["ugh", "gross", "disgusting", "revolting", "ew", "yuck", "take it away", "absolutely not", "filthy"],
    "soft":       ["shh", "whisper", "please", "gently", "sleep", "good night", "close your eyes", "stay right here", "softly", "hush", "it's okay", "its okay"],
}
NEG = re.compile(r"\b(not|never|no|don't|dont|isn't|isnt|wasn't|wasnt|hardly|barely)\b")
TAG = re.compile(r"\[(happy|sad|angry|surprised|fearful|disgusted|soft|neutral)\]", re.I)

EMOS = list(LEX.keys()) + ["neutral"]

def detect(text):
    m = TAG.search(text)
    if m:
        return m.group(1).lower(), TAG.sub("", text).strip()
    low = text.lower()
    scores = {e: 0.0 for e in LEX}
    for e, cues in LEX.items():
        for c in cues:
            idx = 0
            while True:
                i = low.find(c, idx)
                if i < 0: break
                w = low[max(0, i - 18):i]
                if NEG.search(w) and e == "happy":
                    scores["sad"] += 1.0
                else:
                    scores[e] += 1.0
                idx = i + 1
    excl = min(low.count("!"), 3) * 0.5
    caps = 1.5 if re.search(r"\b(?![A-Z]{2,}[a-z])[A-Z]{3,}\b", text) else 0.0
    scores["surprised"] += excl
    scores["happy"] += excl if not caps else 0
    scores["angry"] += caps
    scores["soft"] += min(text.count("...") + low.count("?."), 2) * 0.7
    scores["sad"] += min(text.count("..."), 2) * 0.5
    scores["soft"] += 0.5 if low.endswith(".") and len(text) < 60 and not scores["sad"] else 0
    best = max(scores, key=lambda k: scores[k])
    if scores[best] < 1.0 or best == "neutral":
        return None, text
    return best, text

FALLBACK = {"angry": ["disgusted", "fearful", "surprised"],
            "soft": ["sad", "fearful", "neutral"],
            "fearful": ["surprised", "sad"],
            "disgusted": ["angry", "fearful", "sad"],
            "surprised": ["happy"], "happy": ["neutral"], "sad": ["neutral"]}

def ref_for(voice, emotion):
    """Return {path, text} ref entry for voice+emotion (with nearest-neighbor
    fallback for emotions absent from the dataset), or None."""
    voice = {"zero_two": "hutao", "mi": "hutao"}.get(voice, voice)
    r = refs().get(voice) or {}
    for e in [emotion] + FALLBACK.get(emotion, []):
        if e in r:
            return r[e]
    return None

# Prosody: how fast each emotion talks (GPT-SoVITS speed_factor, 1.0=normal,
# >1 faster). Mirrors human speech: excited/angry compress, sad/soft drag.
# Tuned to stay in 0.9-1.25 — beyond that SoVITS v2 gets artifacty.
PROSODY = {"angry": 1.22, "happy": 1.18, "surprised": 1.20, "fearful": 1.20,
           "disgusted": 1.08, "sad": 0.92, "soft": 0.88, "neutral": 1.10}

def speed_for(emotion, default=1.15):
    return PROSODY.get(emotion, default)


def list_emotions(voice):
    return sorted((refs().get(voice) or {}).keys())

# self-check
if __name__ == "__main__":
    assert detect("[sad] I am fine.")[0] == "sad"
    assert detect("You came back! I love this!")[0] == "happy"
    assert detect("I am not happy about this at all...")[0] in ("sad", "angry")
    assert detect("The meeting is at three o'clock.")[0] is None
    assert detect("ugh, that is revolting, take it away")[0] == "disgusted"
    assert detect("shh, close your eyes, it's okay")[0] == "soft"
    print("emotion_router OK")
