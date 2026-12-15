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
import re as _re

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
    # micro-emotions (2026-09-11): aliases ride ref-clip of a base emotion but
    # get their own prosody -> 7 refs, 15+ feels.
    "excited":      ["yesss", "woohoo", "can't wait", "cant wait", "so hype", "finally", "we did it", "i did it", "lets go", "let's go"],
    "shocked":      ["seriously", "what the", "you're kidding", "youre kidding", "give me a break", "huh? what", "all without me", "without me?"],
    "nervous":      ["fingers crossed", "what if i", "hope it works", "hope that", "gonna mess", "mess up", "awkward", "um,"],
    "sleepy":       ["sleepy", "so tired", "bedtime", "yawn", "five more minutes", "drifting off", "keep my eyes"],
    "comfort":      ["there there", "i'm here", "im here", "you did great", "did your best", "proud of you", "rest now"],
    "teasing":      ["hehe", "tehe", "just kidding", "gotcha", "noooo", "oops", "bet you", "say it back"],
    "disappointed": ["of course", "expected more", "again", "failed again", "typical", "never works", "didn't work", "didnt work"],
    "grumpy":       ["hmph", "tch", "whatever", "leave me alone", "so done", "annoyed", "not in the mood", "go away"],
}
# alias -> base ref clip (emotion voice color); prosody keeps them distinct.
ALIAS = {"excited": "happy", "shocked": "surprised", "nervous": "fearful",
         "sleepy": "soft", "comfort": "soft", "teasing": "surprised",
         "disappointed": "sad", "grumpy": "disgusted"}

# ANGER RETUNE (2026-09-21, Phase A item 4): per-voice angry alias. Hutao's
# dataset HAS real angry slices (4, three >=0.99 conf — Burst/ingame combat
# takes) promoted to the library as explicit 'angry' refs; qiqi's dataset has
# ZERO angry slices, so qiqi's angry rides her disgusted ref (pouty-annoyed
# fits the character; the old fearful fallback sounded scared, not angry).
ALIAS_BY_VOICE = {"qiqi": {"angry": "disgusted"}}

NEG = re.compile(r"\b(not|never|no|don't|dont|isn't|isnt|wasn't|wasnt|hardly|barely)\b")
# WORD-BOUNDARY cue matcher (2026-10-17). The old code used low.find(cue),
# which matched a cue *inside* a bigger word: "ugh" fired on "th**ough**",
# so a calm, caring line ("I'm feeling steady right now-though part of me
# is resting...") was spoken with the DISGUSTED reference clip
# (qiqi_..._Fallen_01.wav, "Don't want to be sealed back up.") and came out
# sounding like trash. Every cue must now match as a whole word.
_CUE_CACHE = {}
def _cue_re(cue: str):
    rx = _CUE_CACHE.get(cue)
    if rx is None:
        rx = _CUE_CACHE[cue] = re.compile(r"(?<![a-z])" + re.escape(cue) + r"(?![a-z])")
    return rx
TAG = re.compile(r"\[(" + "|".join(LEX) + r"|neutral)\]", re.I)

EMOS = list(LEX.keys()) + ["neutral"]

# ── Step 5a (2026-10-17): how much evidence before we may swap a voice? ──────
# Measured library: qiqi has 5 emotions, hutao 6, and EVERY emotion maps to a
# single clip (refs[emotion] is one entry, not a set). With one clip per
# emotion a keyword misfire is not a small wobble - it replaces her timbre with
# a stranger's take (see the 'ugh' in 'though' incident). So auto-routing is
# refused unless a voice really is covered.
MIN_REFS_PER_EMOTION = 3
# Score floor: one weak cue is not enough (step 5c).
MIN_ROUTE_SCORE = 2.0
# Cues that must match as a PHRASE, never as a bare word (step 5c). Each of
# these is a common English word that appears inside innocent sentences, which
# is exactly how 'ugh' ended up matching 'though'.
PHRASE_ONLY_CUES = {
    "ugh", "ew", "wait", "really", "again", "heart", "quiet", "love",
    "dark", "best day", "never mind", "how dare", "ugh you", "stop it",
    "good night", "close your eyes", "stay right here", "it's okay",
    "its okay", "no way", "oh my", "out of nowhere", "can't believe",
    "something is", "gets closer", "afraid of", "please no", "take it away",
    "absolutely not",
}


def clips_for(voice: str, emotion: str):
    """Real clips available for one (voice, emotion). Measured: the library
    stores ONE clip per emotion, so this is 1 - which is the whole point."""
    v = {"zero_two": "hutao", "mi": "hutao"}.get(voice, voice)
    entry = (refs().get(v) or {}).get(emotion)
    if entry is None:
        return 0
    return len(entry) if isinstance(entry, (list, tuple)) else 1


def voice_coverage(voice: str) -> int:
    """Emotions this voice has any real clip for."""
    v = {"zero_two": "hutao", "mi": "hutao"}.get(voice, voice)
    return len(refs().get(v) or {})


def auto_emotion_allowed(voice: str) -> bool:
    """Step 5a: auto-routing is refused unless SOME routable emotion has at
    least MIN_REFS_PER_EMOTION real clips behind it.

    Measured on this machine: qiqi has 5 emotions, hutao 6, but every one of
    them is a single clip, so this returns False for both voices - which is
    the intended outcome. Keyword routing only stays on where it can actually
    choose between several real takes.
    """
    v = {"zero_two": "hutao", "mi": "hutao"}.get(voice, voice)
    r = refs().get(v) or {}
    return any(clips_for(voice, e) >= MIN_REFS_PER_EMOTION for e in r)


# Explicit tags the LLM may emit. Primary route (step 5b): an explicit tag
# always wins over keyword guessing, so she can say how she feels instead of
# us guessing from her own words.
SUPPORTED_TAGS = tuple(sorted(set(LEX) | {"neutral"}))

def detect(text):
    m = TAG.search(text)
    if m:
        return m.group(1).lower(), TAG.sub("", text).strip()
    if not text:
        return None, text
    low = text.lower()
    scores = {e: 0.0 for e in LEX}
    for e, cues in LEX.items():
        for c in cues:
            # Phrase-level cues only match with the words they are defined
            # with (step 5c). A bare "ugh" no longer fires on "though", and a
            # bare "love" no longer fires on "lovely"/"loved" noise.
            pat = (r"(?<![a-z])" + _re.escape(c) + r"\b") if c in PHRASE_ONLY_CUES \
                else None
            if pat is not None:
                if not _re.search(pat + r"(?![a-z])", low):
                    continue
                hits = list(_re.finditer(pat + r"(?![a-z])", low))
            else:
                hits = list(_cue_re(c).finditer(low))
            for m in hits:
                w = low[max(0, m.start() - 18):m.start()]
                if NEG.search(w) and e == "happy":
                    scores["sad"] += 1.0
                else:
                    scores[e] += 1.0
    excl = min(low.count("!"), 3) * 0.5
    caps = 1.5 if re.search(r"\b(?![A-Z]{2,}[a-z])[A-Z]{3,}\b", text) else 0.0
    scores["surprised"] += excl
    scores["happy"] += excl if not caps else 0
    scores["angry"] += caps
    scores["soft"] += min(text.count("...") + low.count("?."), 2) * 0.7
    scores["sad"] += min(text.count("..."), 2) * 0.5
    scores["soft"] += 0.5 if low.endswith(".") and len(text) < 60 and not scores["sad"] else 0
    best = max(scores, key=lambda k: scores[k])
    # Score floor (step 5c): a single weak cue must never move her voice.
    if scores[best] < MIN_ROUTE_SCORE or best == "neutral":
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
    # Voice-specific aliases first (ANGER RETUNE: qiqi angry -> disgusted),
    # then the global alias map, then nearest-neighbor fallback.
    emotion = ALIAS_BY_VOICE.get(voice, {}).get(emotion, emotion)
    emotion = ALIAS.get(emotion, emotion)
    r = refs().get(voice) or {}
    # ANGER RETUNE (2026-09-21): explicit angry refs take priority over the
    # FALLBACK chain (previously qiqi-angry sounded scared via the fearful
    # fallback; hutao-angry got the bored disgusted take).
    for e in [emotion] + FALLBACK.get(emotion, []):
        if e in r:
            return r[e]
    return None

# Prosody: how fast each emotion talks (GPT-SoVITS speed_factor, 1.0=normal,
# >1 faster). Mirrors human speech: excited/angry compress, sad/soft drag.
# Tuned to stay in 0.9-1.25 — beyond that SoVITS v2 gets artifacty.
# ANGER RETUNE (2026-09-21): angry 1.22→1.12 and grumpy 1.16→1.10 — both rode
# fallback clips and the 1.22 zone is artifacty on SoVITS v2 (see comment
# below); slower reads as cold/controlled anger instead of rushed noise.
PROSODY = {"angry": 1.12, "happy": 1.18, "surprised": 1.20, "fearful": 1.20,
           "disgusted": 1.08, "sad": 0.92, "soft": 0.88, "neutral": 1.10,
           "excited": 1.24, "shocked": 1.24, "nervous": 1.16, "sleepy": 0.80,
           "comfort": 0.96, "teasing": 1.14, "disappointed": 0.95, "grumpy": 1.10}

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
    assert detect("Yesss! We did it!")[0] == "excited"
    assert detect("Hmph, whatever, leave me alone")[0] == "grumpy"
    assert detect("Um... what if I mess up?")[0] == "nervous"
    # ANGER RETUNE (2026-09-21): qiqi angry resolves to her disgusted ref
    # (voice-specific alias); hutao resolves to the real angry ref.
    _qr = ref_for("qiqi", "angry")
    assert _qr is not None, "qiqi angry route must resolve to a ref (alias chain)"
    _ha = (refs().get("hutao", {}).get("angry") or {}).get("path", "")
    if _ha:
        _hr = ref_for("hutao", "angry")
        assert _hr is not None and _hr.get("path", "") == _ha, "hutao angry ref not used"
    assert speed_for("angry") == 1.12 and speed_for("grumpy") == 1.10
    assert detect("so tired... five more minutes")[0] == "sleepy"
    assert detect("[teasing] hehe, gotcha")[0] == "teasing"
    assert ref_for("qiqi", "sleepy") is not None  # alias resolves to soft ref
    print("emotion_router OK")
