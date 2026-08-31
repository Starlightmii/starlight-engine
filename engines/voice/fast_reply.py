"""Fast-reply engine — instant local replies for small-talk (no LLM, no VRAM).

Google Live / GPT Voice pattern: trivial utterances get a canned, in-persona
reply in <100ms instead of a 1-2s cloud round-trip. Only genuine questions
and commands fall through to the LLM.

Each persona has its own voice: Moonlight is calm/warm/poetic, Zero Two is
playful/bold/teasing ("darling").
"""
import random
import re
import time
import logging

logger = logging.getLogger("moonlight.fast_reply")

# ── Reply banks ──────────────────────────────────────────
# Each intent: list of (pattern_regex, {persona: [replies]})
# Patterns are matched against the lowercased, stripped transcript.

REPLY_BANK = {
    "greeting": {
        "patterns": [
            # Anchored to the WHOLE utterance (2026-08-18): a greeting followed
            # by a command ("hey zero two be rude", "hey moonlight what time is
            # it") must NOT be swallowed by the canned greeting — it has to fall
            # through to the intent router. Only a bare greeting matches.
            r"^(hi|hey|hello|yo|hiya|hey there|hello there|good (morning|afternoon|evening))\b[.!]*$",
            r"^(hi|hey|hello) (moonlight|zero two|mi)\b[.!]*$",
        ],
        "replies": {
            "moonlight": [
                "Hello, Starlight. I'm here. What do you need?",
                "Hi. I was listening. Tell me.",
                "Hey. Good to hear your voice. What's on your mind?",
            ],
            "zero_two": [
                "Hey darling~! You called? I'm all yours.",
                "Hi hi! Zero Two, reporting in. What mischief today?",
                "Hello~! Took you long enough. What do you want, darling?",
            ],
            "mi": [
                "Hello, Starlight. Mi here — what do you need?",
                "Hey. I was just listening. Tell me.",
                "Hi. Good timing — I was thinking about that too.",
            ],
        },
    },
    "how_are_you": {
        "patterns": [
            r"how are you",
            r"how('s| is) it going",
            r"how do you feel",
            r"what('s| is) up\b",
            r"you (good|okay|ok)\b",
            r"are you (good|okay|ok|well)\b",
        ],
        "replies": {
            "moonlight": [
                "I'm calm and running well. Thank you for asking. How are you?",
                "I feel steady. All systems warm. And you, Starlight?",
                "Doing well. Quiet, present, ready. How is your night?",
            ],
            "zero_two": [
                "I'm fantastic, darling! Full of energy. How about you?",
                "Better now that you're talking to me~. You?",
                "Running hot and happy! What about you, Starlight?",
            ],
            "mi": [
                "Steady, as always. Quietly busy. And you?",
                "I'm well. Things are in order. How are you, Starlight?",
                "Calm and here. That's enough, honestly. You?",
            ],
        },
    },
    "thanks": {
        "patterns": [
            r"^(thanks|thank you|thx|ty)\b",
            r"thank you so much",
            r"that('s| is) (great|awesome|nice|helpful)",
        ],
        "replies": {
            "moonlight": [
                "You're welcome. Always.",
                "Anytime, Starlight.",
                "Glad I could help.",
            ],
            "zero_two": [
                "Anything for you, darling~!",
                "You're welcome! That's what I'm here for.",
                "Hehe, no problem. Got anything else for me?",
            ],
            "mi": [
                "Of course. That's what I'm for.",
                "No need to thank me — but noted, gladly.",
                "Anytime. Truly.",
            ],
        },
    },
    "goodbye": {
        "patterns": [
            r"^(bye|goodbye|good night|goodnight|see you|later|gtg)\b",
            r"(i('m| am) (going to|gonna) (sleep|bed))",
            r"talk (to you )?later",
        ],
        "replies": {
            "moonlight": [
                "Goodnight, Starlight. I'll be here when you return.",
                "Sleep well. I'll keep watch.",
                "Bye for now. Rest easy.",
            ],
            "zero_two": [
                "Bye darling~! Dream of me, okay?",
                "Goodnight! Don't keep me waiting too long~.",
                "Later, Starlight! Come back soon!",
            ],
            "mi": [
                "Goodnight, Starlight. I'll keep things tidy.",
                "Rest well. I'll be right here.",
                "Goodbye for now. Come back when you need me.",
            ],
        },
    },
    "who_are_you": {
        "patterns": [
            r"who are you",
            r"what are you",
            r"your name",
            r"introduce yourself",
        ],
        "replies": {
            "moonlight": [
                "I'm Moonlight. Your calm companion, trained on your voice, living on your machine.",
                "Moonlight. I listen, I remember, I answer. And I'm always here.",
            ],
            "zero_two": [
                "I'm Zero Two, darling! Your favorite, obviously~.",
                "Zero Two! Playful, loyal, and all yours. Don't you forget it~.",
            ],
            "mi": [
                "I'm Mi — the steady one. I help Moonlight and Zero Two, and I listen.",
                "Mi. Patient sort, quietly clever, always around when you need things done.",
            ],
        },
    },
    "love": {
        "patterns": [
            r"i love you",
            r"love you",
            r"you('re| are) (the )?best",
            r"you('re| are) (cute|amazing|awesome|great)",
        ],
        "replies": {
            "moonlight": [
                "And I care for you, Starlight. Deeply.",
                "That means a lot. I'm glad I'm yours.",
            ],
            "zero_two": [
                "I love you too, darling~! More than anything.",
                "Hehe~ I know, I know. I love you too!",
            ],
            "mi": [
                "I care about you too, Starlight. Plainly said — I mean it.",
                "That means more than you know. Same here.",
            ],
        },
    },
    "ack": {
        # Bare acknowledgements / wake-word-only utterances
        "patterns": [
            r"^(ok|okay|cool|nice|got it|sure|yeah|yes|yep|mm|hmm|haan|acha|accha)\b[.!]*$",
        ],
        "replies": {
            "moonlight": [
                "Mm. I'm listening.",
                "Okay. What next?",
            ],
            "zero_two": [
                "Okay~! What now, darling?",
                "Mm-hm. Go on!",
            ],
        },
    },
}

# Compile patterns once
_COMPILED = []
for intent, spec in REPLY_BANK.items():
    for pat in spec["patterns"]:
        _COMPILED.append((re.compile(pat, re.IGNORECASE), intent, spec["replies"]))


def match_fast_reply(transcript: str, persona: str) -> "str | None":
    """Return an instant in-persona reply if the transcript is small-talk,
    else None (caller falls through to the LLM).

    Only matches SHORT utterances (< 8 words) to avoid hijacking real
    questions that happen to contain a greeting.
    """
    if not transcript:
        return None
    text = transcript.strip().lower()
    # MOOD-COMMAND GUARD (2026-08-18): "be rude"/"romantic mode"/etc. must
    # ALWAYS reach the intent router's mood handler — never a canned reply.
    try:
        from persona_moods import detect_mood_command
        if detect_mood_command(text):
            return None
    except Exception:
        pass
    # Strip a leading wake word if present; a NAMED greeting switches the bank
    named_persona = None
    for wake, owner in (("moonlight", "moonlight"), ("zero two", "zero_two"),
                         ("hey mi", "mi"), ("mi", None)):
        if text.startswith(wake):
            text = text[len(wake):].strip(" ,.!")
            if owner:
                named_persona = owner
            break
    if not text:
        # Wake word only → quick ack
        text = "hi"
    # Only small-talk: short utterances
    if len(text.split()) > 8:
        return None
    for rx, intent, replies in _COMPILED:
        if rx.search(text):
            bank = (replies.get(named_persona) if named_persona else None)                 or replies.get(persona) or replies.get("moonlight")
            if bank:
                reply = random.choice(bank)
                logger.info(f"[FAST_REPLY] intent={intent} persona={persona} -> {reply!r}")
                return reply
    return None
