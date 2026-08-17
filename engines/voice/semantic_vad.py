"""Module 6: Semantic VAD — detect complete thoughts from ASR partials.

Instead of waiting 1.2s of silence, analyze the rolling transcript
for grammatical completeness. If complete + 0.3s silence → fire.
If incomplete → keep mic open even during long pauses.
"""

import re
import logging
from typing import Optional

logger = logging.getLogger("moonlight.semantic_vad")


class SemanticVAD:
    """Grammatical completeness detector for ASR partial transcripts.

    P3 (Phase 8) completeness heuristic (spec):
      - ends with sentence-final punctuation (. ? ! ।)  → complete
      - ends with a trailing connector (and/the/to/ki/ka/ke/hai …) → incomplete
      - >= min_words (3) words and no trailing connector → complete
      - otherwise → incomplete (hold the mic)
    """

    def __init__(self, min_silence_after_complete: float = 0.3, min_words: int = 3):
        self.current_transcript = ""
        self._is_complete = False
        self.min_silence = min_silence_after_complete
        self.min_words = min_words

        # Sentence-ending punctuation
        self.sentence_enders = {".", "?", "!", "\u0964"}  # includes Hindi danda

        # Incomplete-ending patterns (sentence trails off)
        # Matches words that typically start a phrase that isn't finished
        self.incomplete_patterns = [
            r"\bthe\s*$", r"\ba\s*$", r"\ban\s*$",
            r"\bto\s*$", r"\bof\s*$", r"\band\s*$",
            r"\bbut\s*$", r"\bor\s*$", r"\bif\s*$",
            r"\bwhen\s*$", r"\bwhere\s*$", r"\bhow\s*$",
            r"\bwhat\s*$", r"\bwhich\s*$", r"\bthat\s*$",
            r"\bis\s*$", r"\bare\s*$", r"\bwas\s*$",
            r"\bwill\s*$", r"\bcan\s*$", r"\bcould\s*$",
            r"\bshould\s*$", r"\bwould\s*$",
            # Hindi incomplete markers
            r"\b\u0915\u094d\u092f\u093e\s*$",  # kya (what)
            r"\b\u0915\u0948\u0938\u0947\s*$",  # kaise (how)
            r"\b\u0915\u0939\u093e\u0901\s*$",  # kahan (where)
            r"\b\u0915\u094d\u092f\u094b\u0902\s*$",  # kyon (why)
            r"\b\u0914\u0930\s*$",  # aur (and)
            r"\b\u092e\u0948\u0902\s*$",  # main (I)
            r"\b\u0928\u0947\s*$",  # ne (ergative)
            r"\b\u0915\u094b\s*$",  # ko (to)
            r"\b\u0938\u0947\s*$",  # se (from)
            # P3 (Phase 8): Hindi postpositions/copula as trailing connectors
            r"\b\u0915\u0940\s*$",   # की (ki — of)
            r"\b\u0915\u093e\s*$",   # का (ka — of)
            r"\b\u0915\u0947\s*$",   # के (ke — of)
            r"\b\u0939\u0948\s*$",   # है (hai — is)
            r"\b\u0939\u0948\u0902\s*$",  # हैं (hain — are)
            r"\b\u0925\u093e\s*$",   # था (tha — was)
            r"\b\u0925\u0940\s*$",   # थी (thi — was)
            # romanized Hindi connectors (ASR may emit these)
            r"\bki\s*$", r"\bka\s*$", r"\bke\s*$",
            r"\bhai\s*$", r"\bhain\s*$", r"\btha\s*$", r"\bthi\s*$",
            r"\baur\s*$", r"\bko\s*$", r"\bse\s*$", r"\bne\s*$",
        ]
        self._compiled = [re.compile(p, re.IGNORECASE) for p in self.incomplete_patterns]

    def update_transcript(self, partial: str):
        """Called on each ASRPartial event.

        Args:
            partial: rolling transcript text from ASR
        """
        self.current_transcript = partial.strip()
        self._is_complete = self._check_completeness()
        logger.debug(
            f"[SEMANTIC_VAD] transcript='{self.current_transcript[:60]}' "
            f"complete={self._is_complete}"
        )

    def _check_completeness(self) -> bool:
        """Check if transcript looks like a complete thought (P3 spec)."""
        if not self.current_transcript:
            return False

        # 1. Ends with sentence-final punctuation → complete
        if self.current_transcript[-1] in self.sentence_enders:
            return True

        # 2. Ends with a trailing connector → incomplete (hold the mic)
        for pattern in self._compiled:
            if pattern.search(self.current_transcript.lower()):
                return False

        # 3. >= min_words (3) words and no trailing connector → complete
        words = self.current_transcript.split()
        if len(words) >= self.min_words:
            return True

        # 4. < min_words → incomplete (hold for more speech)
        return False

    def is_complete(self) -> bool:
        """Check if the current transcript represents a complete thought."""
        return self._is_complete

    def reset(self):
        """Clear transcript for next command."""
        self.current_transcript = ""
        self._is_complete = False

    def stats(self) -> dict:
        return {
            "transcript": self.current_transcript[:80],
            "is_complete": self._is_complete,
            "min_silence": self.min_silence,
        }
