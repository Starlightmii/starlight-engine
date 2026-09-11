"""nlp_tts — light English text normalization + cleanup for TTS input.
Stdlib-only (ponytail: regex lexicon beats a spaCy dep on a 6GB box).
Fixes what GPT-SoVITS mangles: "3pm"->"three pm", "dr."->"doctor", emojis,
markdown, URLs, stray symbols. Runs on every /say+/synthesize text."""
import re
import unicodedata

# Unicode/emoji strip: keep ASCII + basic punctuation only.
_ASCII_RE = re.compile(r"[^\x09\x0A\x20-\x7E]+")
_MARKDOWN_RE = re.compile(r"\*\*(.+?)\*\*|\*(.+?)\*|`([^`]+)`|^#{1,6}\s*", re.M)
_URL_RE = re.compile(r"https?://\S+|www\.\S+")
_EMAIL_RE = re.compile(r"([\w.+-]+)@([\w-]+\.[\w.]+)")

_NUM_WORDS = [(1000000, "million"), (1000, "thousand")]
_ONES = "zero one two three four five six seven eight nine ten eleven twelve " \
        "thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]

def _say_int(n):
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("-" + _ONES[n % 10] if n % 10 else "")
    if n < 1000:
        s = _ONES[n // 100] + " hundred"
        return s + (" and " + _say_int(n % 100) if n % 100 else "")
    for v, name in _NUM_WORDS:
        if n >= v:
            s = _say_int(n // v) + " " + name
            r = n % v
            return s + (" " + _say_int(r) if r else "")
    return str(n)

def _say_year(y):
    if 2000 <= y < 2100:
        return "two thousand" + (" and " + _say_int(y - 2000) if y > 2000 else "")
    return _say_int(y // 100) + " " + _say_int(y % 100)

def _say_time(m):
    h, mi, suf = int(m.group(1)), m.group(2), (m.group(3) or "").lower()
    hh = _say_int(h if 1 <= h <= 12 else (h % 12 or 12))
    out = hh + (" thirty" if mi == "30" else (" o'clock" if mi == "00" else " " + _say_int(int(mi))))
    if suf:
        out += " " + ("a m" if suf == "am" else "p m")
    return out

# Abbreviations where a period must NOT split sentences / must expand.
_ABBREV = {
    "dr.": "doctor", "mr.": "mister", "mrs.": "missus", "ms.": "miss",
    "st.": "saint", "jr.": "junior", "sr.": "senior", "vs.": "versus",
    "etc.": "etcetera", "e.g.": "for example", "i.e.": "that is",
    "a.m.": "a m", "p.m.": "p m", "no.": "number", "fig.": "figure",
    "prof.": "professor", "mt.": "mount", "inc.": "incorporated",
    "tv": "t v", "fm": "f m", "am": "a m", "ok": "okay", "lol": "laugh out loud",
}

def normalize(text):
    """Full cleanup: markdown -> emails/urls -> emojis -> abbrevs -> numbers."""
    if not text:
        return text
    t = unicodedata.normalize("NFKD", text)
    t = _URL_RE.sub("link", t)
    t = _EMAIL_RE.sub(lambda m: m.group(1).replace(".", " dot ") + " at " + m.group(2).replace(".", " dot "), t)
    def md(m):
        return m.group(1) or m.group(2) or m.group(3) or ""
    t = _MARKDOWN_RE.sub(md, t)
    t = _ASCII_RE.sub(" ", t)
    # time: 3pm / 3:30pm / 7:05 am
    def _time(m):
        hh = _say_int(int(m.group(1)) or 12)
        mi = m.group(2) or "00"
        suf = (m.group(3) or "").replace(".", "").lower()
        return hh + (" thirty" if mi == "30" else (" o'clock" if mi == "00" else " " + _say_int(int(mi)))) + (" " + ("a m" if suf == "am" else " p m") if suf else "")
    t = re.sub(r"\b(1?[0-9]|2[0-4])(?::([0-5][0-9]))?\s*([ap])\.?m\.?\b", lambda m: _time(m) if m.lastindex else m.group(0), t)
    # dates: 2026-09-11 or 11/09/2026
    t = re.sub(r"\b(\d{4})-(0[1-9]|1[0-2])-(\d{2})\b",
               lambda m: _say_int(int(m.group(2))) + " " + ["january","february","march","april","may","june","july","august","september","october","november","december"][int(m.group(2))-1] + " " + _say_int(int(m.group(3))) + " " + _say_year(int(m.group(1))), t)
    # decimals 3.5 -> "three point five" (protect before integer pass)
    t = re.sub(r"\b(\d+)\.(\d+)\b",
               lambda m: _say_int(int(m.group(1))) + " point " + " ".join(_ONES[int(c)] for c in m.group(2)), t)
    # standalone integers
    t = re.sub(r"\b(\d{1,6})\b", lambda m: _say_int(int(m.group(1))), t)
    # abbreviations (word-boundary, lowercase match)
    for k, v in sorted(_ABBREV.items(), key=lambda x: -len(x[0])):
        pat = r"(?<![A-Za-z])" + re.escape(k) + (r"(?![A-Za-z])" if k.endswith(".") else r"\b")
        t = re.sub(pat, v, t, flags=re.I)
    t = re.sub(r"[ \t]{2,}", " ", t).strip()
    return t

if __name__ == "__main__":
    assert _say_year(1984) == "nineteen eighty-four"
    assert _say_int(3) == "three"
    n = normalize("Meet me at **3:30pm** on 2026-09-11 ☕ — it's ~10 minutes, dr. who style. https://x.com/a b")
    assert "thirty" in n and "september" in n and "doctor" in n and "link" in n and "☕" not in n, n
    print("OK:", n)
