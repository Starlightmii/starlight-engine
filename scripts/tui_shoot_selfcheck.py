"""Self-check for scripts/tui_shoot.py — the SVG geometry + numeric parsing.

Run: python3 scripts/tui_shoot_selfcheck.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tui_shoot as ts  # noqa: E402


def main() -> int:
    # B-001: the pattern matches the quoted clip-path Textual actually emits
    line = 'class="x" clip-path="url(#terminal-line-7)" y="190.8"'
    m = ts._CLIP_RE.search(line)
    assert m and m.group(1) == "7", "B-001 clip regex must match quoted attr"
    assert ts._CLIP_RE.search(line.replace(" ", "")), "B-001 space-stripped form"

    # S-001: units parse; junk and blanks fall back to the default
    for raw, want in [("190.8", 190.8), ("12px", 12.0), ("3.5em", 3.5),
                      ("20pt", 20.0), ("40%", 40.0), ("", 0.0), (None, 0.0),
                      ("auto", 0.0), ("-4.5", -4.5), (" 7.25 ", 7.25)]:
        got = ts._num(raw)
        assert got == want, f"S-001 _num({raw!r}) = {got!r}, want {want!r}"

    # B-002: text baselines and rect tops land on the SAME row n
    for n in (0, 1, 7, 39, 45):
        t_row = ts._row_index(None, str(ts.TEXT_BASE + ts.LINE_H * n))
        r_row = ts._row_of(ts.RECT_TOP + ts.LINE_H * n, ts.RECT_TOP)
        assert t_row == r_row == n, f"B-002 row {n}: text={t_row} rect={r_row}"

    # B-002: the true clip-path line id wins over any y estimate
    assert ts._row_index("7", "20.0") == 7, "B-002 clip id must take priority"

    print("tui_shoot self-check: PASS (match, units, aligned rows, id priority)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
