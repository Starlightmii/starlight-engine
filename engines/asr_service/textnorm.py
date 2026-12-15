"""Post-ASR written-form normalizer (P2-3) and WER helpers for the fixture bench.

Single source of truth for comparing fixture references with hypotheses:
  normalize()  lowercase -> strip punctuation (apostrophes kept) -> collapse
               whitespace -> apply the P2-3 written-form map on both sides.
  wer()        word-level edit distance with sub/ins/del counts.
  term_hit_rate()  fraction of the ref's vocabulary terms the hyp also contains.
"""
from __future__ import annotations

import re

WRITTEN_FORMS: tuple[tuple[str, str], ...] = (
    ("llama c p p", "llama.cpp"),
    ("llama cpp", "llama.cpp"),
    ("gpt so vits", "gpt-sovits"),
    ("gpt sovits", "gpt-sovits"),
    ("a s r", "asr"),
)

VOCABULARY_TERMS: tuple[str, ...] = (
    "Starlight", "Moonlight", "Parakeet", "Nemotron", "Python", "PyTorch",
    "CUDA", "Linux", "ASR", "VAD", "LLM", "GPT SoVITS", "llama",
)

_APOSTROPHES = str.maketrans({
    "\u2019": "'", "\u2018": "'", "\u02bc": "'", "\u00b4": "'", "`": "'",
})
_NON_WORD = re.compile(r"[^a-z0-9' ]+")
_WHITESPACE = re.compile(r"\s+")


def strip_punctuation(text: str) -> str:
    text = (text or "").lower().translate(_APOSTROPHES)
    text = _NON_WORD.sub(" ", text)
    return _WHITESPACE.sub(" ", text).strip()


def apply_written_forms(text: str) -> str:
    for spoken, written in WRITTEN_FORMS:
        text = re.sub(rf"\b{re.escape(spoken)}\b", written, text)
    return text


def normalize(text: str) -> str:
    return apply_written_forms(strip_punctuation(text))


def tokens(text: str) -> list[str]:
    return normalize(text).split()


def _contains(seq: list[str], haystack: list[str]) -> bool:
    if not seq:
        return False
    n = len(seq)
    return any(haystack[i:i + n] == seq for i in range(len(haystack) - n + 1))


def _expanded(token_list: list[str]) -> list[str]:
    """Canonical tokens plus their dot/hyphen components, so the vocab term
    'llama' still hits the normalized written form 'llama.cpp'."""
    out: list[str] = []
    for tok in token_list:
        out.append(tok)
        parts = [p for p in re.split(r"[.\-]", tok) if p]
        if len(parts) > 1:
            out.extend(parts)
    return out


def wer_report(reference: str, hypothesis: str) -> dict:
    ref = tokens(reference)
    hyp = tokens(hypothesis)
    n, m = len(ref), len(hyp)

    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        dp[i][0] = i
    for j in range(1, m + 1):
        dp[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            cost = 0 if ref[i - 1] == hyp[j - 1] else 1
            dp[i][j] = min(
                dp[i - 1][j - 1] + cost,
                dp[i - 1][j] + 1,
                dp[i][j - 1] + 1,
            )

    subs = ins = dele = 0
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and ref[i - 1] == hyp[j - 1] and dp[i][j] == dp[i - 1][j - 1]:
            i, j = i - 1, j - 1
        elif i > 0 and j > 0 and dp[i][j] == dp[i - 1][j - 1] + 1:
            subs += 1
            i, j = i - 1, j - 1
        elif i > 0 and dp[i][j] == dp[i - 1][j] + 1:
            dele += 1
            i -= 1
        else:
            ins += 1
            j -= 1

    errors = dp[n][m]
    if n == 0:
        rate = 0.0 if m == 0 else None
    else:
        rate = errors / n
    return {
        "wer": rate,
        "errors": errors,
        "ref_words": n,
        "hyp_words": m,
        "substitutions": subs,
        "insertions": ins,
        "deletions": dele,
        "ref_norm": " ".join(ref),
        "hyp_norm": " ".join(hyp),
    }


def term_hit_rate(reference: str, hypothesis: str,
                  terms: tuple[str, ...] = VOCABULARY_TERMS) -> dict:
    ref = _expanded(tokens(reference))
    hyp = _expanded(tokens(hypothesis))
    expected = [t for t in terms if _contains(tokens(t), ref)]
    hit = [t for t in expected if _contains(tokens(t), hyp)]
    missing = [t for t in expected if t not in hit]
    return {
        "terms_in_ref": expected,
        "hit": hit,
        "missing": missing,
        "total": len(expected),
        "rate": (len(hit) / len(expected)) if expected else None,
    }
