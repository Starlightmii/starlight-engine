"""Emotion lexicon — makes the TTS voices emote for real.

GPT-SoVITS renders vocalizations like "hahaha", "hehe", "aww", "hmm" as actual
laugh/sigh/thinking SOUNDS in the trained voice (verified 2026-08-16). So the
LLM is instructed to sprinkle them in when the user's tone calls for it, and
this module:
  1. detects the user's emotional tone from the transcript,
  2. injects a tone hint into the system prompt so the persona matches energy,
  3. provides the emotion-token vocabulary per persona,
  4. cleans emotion tokens OUT of text stored in conversation history
     (keeps history clean) while leaving them in the spoken text.
"""
import re
import logging

logger = logging.getLogger("moonlight.emotion")

# ── User tone detection ──────────────────────────────────
_TONE_PATTERNS = {
    "happy": [
        r"\bhaha+\b", r"\bhehe+\b", r"\blol\b", r"\blmao\b", r":\)", r":D",
        r"\bfunny\b", r"\bjoke\b", r"\bawesome\b", r"\bamazing\b", r"\bgreat\b",
        r"\bexcited\b", r"\byay\b", r"\bwoohoo\b", r"\bnice\b", r"\bcool\b",
    ],
    "sad": [
        r"\bsad\b", r"\bupset\b", r"\bcrying\b", r"\bdepressed\b", r"\blonely\b",
        r"\btired\b", r"\bexhausted\b", r"\bawful\b", r"\bterrible\b", r"\bhurt\b",
        r"\bmiss\b", r"\bsigh\b", r":\(",
    ],
    "angry": [
        r"\bangry\b", r"\bannoyed\b", r"\bfrustrat", r"\bfurious\b", r"\bhate\b",
        r"\bdamn\b", r"\bstupid\b", r"\bwtf\b",
    ],
    "surprised": [
        r"\bwow\b", r"\bwhoa\b", r"\bno way\b", r"\breally\b\??$", r"\bomg\b",
        r"\bunbelievable\b", r"\bseriously\b\??$",
    ],
    "affectionate": [
        r"\blove\b", r"\bsweet\b", r"\bcute\b", r"\bthank", r"\bmiss you\b",
        r"\bdarling\b", r"\bhug\b",
    ],
}
_COMPILED_TONES = {tone: [re.compile(p, re.IGNORECASE) for p in pats]
                   for tone, pats in _TONE_PATTERNS.items()}

# ── Per-persona emotion vocabulary ───────────────────────
# These are the vocalizations each persona may use. GPT-SoVITS renders them
# as real sounds in the trained voice.
EMOTION_VOCAB = {
    "moonlight": {
        "happy": "haha, hehe, mm",
        "sad": "aww, hmm, *soft sigh*",
        "angry": "hmph, tsk",
        "surprised": "oh, wow, hmm",
        "affectionate": "aww, mm, hehe",
        "neutral": "mm, hmm",
    },
    "mi": {
        "happy": "mm, hm hm, ah",
        "sad": "mm... hmm",
        "angry": "hmph, tsk",
        "surprised": "oh? ah, hm",
        "affectionate": "mm, ah",
        "neutral": "mm, hm",
    },
    "zero_two": {
        "happy": "hahaha, hehehe, hihihi",
        "sad": "aww, hmm, *sigh*",
        "angry": "hmph, tsk",
        "surprised": "wow, ehh, no way",
        "affectionate": "hehehe, hihihi, aww",
        "neutral": "hehe, hmm",
    },
}

_TONE_GUIDANCE = {
    "happy": "The user sounds happy/playful. Match their energy — you may laugh (write 'hahaha' or 'hehe' as real words).",
    "sad": "The user sounds down. Be gentle and comforting. A soft 'aww' or 'hmm' is welcome.",
    "angry": "The user sounds frustrated. Stay calm, validating, don't escalate. Your voice may carry mild irritation (write 'hmph' or 'tsk' as words) but keep it controlled.",
    "grumpy": "The user pushed a sore spot. A small 'hmph' or 'tch' fits — pouty, not furious.",
    "surprised": "The user sounds surprised. React with genuine surprise ('wow', 'oh').",
    "affectionate": "The user sounds warm/affectionate. Reciprocate warmly.",
    "neutral": "",
}


def detect_tone(transcript: str) -> str:
    """Return the dominant emotional tone of the user's transcript."""
    if not transcript:
        return "neutral"
    text = transcript.lower()
    best_tone, best_hits = "neutral", 0
    for tone, patterns in _COMPILED_TONES.items():
        hits = sum(1 for p in patterns if p.search(text))
        if hits > best_hits:
            best_tone, best_hits = tone, hits
    return best_tone


def emotion_prompt_addendum(persona: str, transcript: str) -> str:
    """Build the emotion instruction appended to the system prompt for this turn.

    Tells the persona the user's detected tone and which vocalizations it may
    use, so GPT-SoVITS renders real laughs/sighs in the trained voice.
    """
    tone = detect_tone(transcript)
    vocab = EMOTION_VOCAB.get(persona, EMOTION_VOCAB["moonlight"])
    guidance = _TONE_GUIDANCE.get(tone, "")
    allowed = vocab.get(tone, vocab["neutral"])
    parts = []
    if guidance:
        parts.append(guidance)
    parts.append(
        f"You may naturally weave short vocalizations into your reply when they fit — "
        f"for this tone, prefer: {allowed}. Write them as plain words (e.g. 'hahaha', 'aww', 'hmm') "
        f"so they are spoken aloud. Use at most one or two per reply; never overdo it."
    )
    return " ".join(parts)


# Emotion tokens to strip from text stored in conversation history (keep the
# spoken text intact; only clean the memory).
_EMOTION_TOKEN_RE = re.compile(
    r"\b(ha(ha)+|he(he)+|hi(hi)+|aw+|wo+w|oh+|mm+|hmm+|hmph|tsk|ehh)\b|\*[^*]{1,20}\*",
    re.IGNORECASE,
)


def strip_emotion_tokens(text: str) -> str:
    """Remove laugh/sigh vocalizations + *action* markers from history text."""
    if not text:
        return text
    cleaned = _EMOTION_TOKEN_RE.sub("", text)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    cleaned = re.sub(r"^\s*[,.\-:;!]+\s*", "", cleaned)
    # Collapse orphaned punctuation left by removals (". ." → ".", ", ," → ",")
    cleaned = re.sub(r"([,.\-:;!])\s*([,.\-:;!])+", r"\1", cleaned)
    cleaned = re.sub(r"\s+([,.\-:;!])", r"\1", cleaned)
    return cleaned.strip()
