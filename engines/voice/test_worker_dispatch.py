"""Worker delegation tests — [voice: worker] tag protocol.

Run: cd /home/starlight/Projects/starlight && python3 -c "
import sys; sys.path.insert(0,'engines/voice'); sys.path.insert(0,'.')
import test_worker_dispatch
for n in dir(test_worker_dispatch):
    if n.startswith('test_'):
        getattr(test_worker_dispatch, n)(); print('PASS', n)"
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))


def test_split_basic():
    from voice_loop import split_worker_lines
    lines, voices = split_worker_lines(
        "Normal line.\n[voice: javert] Alert: disk full.\nBack to me.")
    assert lines == ["Normal line.", "Alert: disk full.", "Back to me."]
    assert voices == [None, "javert", None]


def test_split_unknown_worker_ignored():
    from voice_loop import split_worker_lines
    lines, voices = split_worker_lines("[voice: mario] hi")
    assert lines == ["hi"] and voices == [None]


def test_split_inline_not_matched():
    from voice_loop import split_worker_lines
    # tag only counts at line start
    lines, voices = split_worker_lines("hello [voice: javert] there.")
    assert lines == ["hello [voice: javert] there."] and voices == [None]


def test_split_cap():
    from voice_loop import split_worker_lines
    tagged = "\n".join(f"[voice: javert] line {i}" for i in range(5))
    lines, voices = split_worker_lines(tagged)
    delegated = [v for v in voices if v]
    assert len(delegated) == 2, f"cap should limit to 2, got {len(delegated)}"
    # overflow lines fall back to persona voice (None)
    assert voices == ["javert", "javert", None, None, None]


def test_split_strips_tag_from_text():
    from voice_loop import split_worker_lines
    lines, _ = split_worker_lines("[voice: cosette]   Once upon a time. ")
    assert lines == ["Once upon a time."]


def test_wake_strip_mi_safe():
    # "hey mi" is in the strip list; bare "mi" is NOT (would clip "milk")
    import re
    WAKE = ["moonlight", "moon lite", "moon light", "moonlite",
            "zero two", "zero2", "zero too", "002", "zero to", "darling", "hey mi"]

    def strip(t):
        t = t.strip()
        while True:
            low = t.lower().lstrip(" ,.-")
            m = next((p for p in WAKE if low.startswith(p)), None)
            if not m:
                break
            t = t.lstrip(" ,.-")[len(m):].lstrip(" ,.-")
        return t

    assert strip("hey mi what time is it") == "what time is it"
    assert strip("milk is cold") == "milk is cold"
    assert strip("moonlight play music") == "play music"
