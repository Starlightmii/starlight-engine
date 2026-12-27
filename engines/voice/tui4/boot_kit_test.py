"""The boot checklist uses the kit's geometry and the active Starlight palette.

The kit's r3-01-boot.svg is the reference. The rows are measured here (the
kit's are a mock: "arch · rtx 3050", ":9885", "7.6 s"), so a text
diff would drown the signal in honest differences. What must NOT drift
is the FRAME:

  * the stack is 84 cells wide, centred — every row's columns land on
    the same cells as the kit's (glyph at 33, name at 37, detail at 53,
    seconds at 109);
  * the six row names, in the kit's order;
  * the glyph vocabulary (✓ done, ◌ run, · wait) and their colours;
  * the run row's bar starts under the DETAIL column (53) and its
    percentage lands in the seconds column (109);
  * the ready bar is 62 cells of `━` track with the readout right-aligned
    in the last 22;
  * the wordmark is the kit's flat tracked "s t a r l i g h t" under
    "·      ✦      ·";
  * the chip row is the kit's own: "esc skip — start with what's ready"
    and "l boot log".

The reference is parsed out of the kit's own SVG (one <text> per cell
run, x/12.2 = column, y/24.4 = row), so the test compares against the
KIT's bytes, not against a hand-written expectation that could drift
with it.

Run: /opt/starlight-venvs/moonlight-v2/bin/python -m pytest \
        engines/voice/tui4/boot_kit_test.py -q
"""
from __future__ import annotations

import asyncio
import html
import json
import os
import re
import time
from pathlib import Path

os.environ.setdefault("TUI4_FROZEN", "1")

from engines.voice.tui4 import boot  # noqa: E402
from engines.voice.tui4.app import StarlightApp  # noqa: E402
from engines.voice.tui4.boot import BootScreen  # noqa: E402

KIT = (Path(__file__).resolve().parents[3] /
       "New Updates/starlight_ui_kit/shots/r3-01-boot.svg")

_STATS = {
    "wake": {"threshold": {"moonlight": 0.22, "zero_two": 0.08},
             "models_loaded": ["moonlight", "zero_two"]},
    # the ENGINE's editable word list — she answers to these, matched
    # against the ASR transcript (there is no wake-word model)
    "wake_words": {"moonlight": ["moonlight", "moon lite"],
                   "zero_two": ["zero two", "zero2"]},
    "capture": {"device": "11", "device_label": "analog",
                "native_rate": 16000},
    "vad_telemetry": {"backend": "FireRed (omnivad/NCNN)",
                      "mean_frame_ms_current": 0.43},
}


def _cells(svg: str) -> dict[tuple[int, int], tuple[str, str]]:
    """(row, col) → (char, fill) — the SVG's own cells."""
    css = dict(re.findall(r"\.terminal-\d+-r(\d+) \{ fill: ([^}]+)\}",
                          svg))
    out: dict[tuple[int, int], tuple[str, str]] = {}
    body = svg.split("</style>")[-1]
    for attrs, txt in re.findall(r"<text\b([^>]*)>(.*?)</text>", body, re.S):
        m = re.search(r'x="([\d.]+)"', attrs)
        n = re.search(r'y="([\d.]+)"', attrs)
        c = re.search(r'class="terminal-\d+-r(\d+)"', attrs)
        if not m or not n:
            continue
        col = round(float(m.group(1)) / 12.2)
        row = round((float(n.group(1)) - 20) / 24.4)
        # the export writes spaces as &nbsp; — normalise so the
        # comparisons are about the text, not the entity
        text = html.unescape(re.sub(r"<[^>]+>", "", txt)).replace("\xa0", " ")
        fill = (css.get(c.group(1), "?") if c else "?").strip()
        for i, ch in enumerate(text):
            out[(row, col + i)] = (ch, fill)
    return out


def _line(cells, row: int, lo: int = 0, hi: int = 150) -> str:
    return "".join(cells.get((row, c), (" ", ""))[0] for c in range(lo, hi))


def _fake(monkeypatch, tts_loading: bool):
    def run(cmd, timeout=8):
        if cmd[0] == "systemctl":
            return "\n\n".join(
                f"Id={unit}\n"
                "ActiveState=active\nSubState=running\nLoadState=loaded\n"
                "ActiveEnterTimestamp=Wed 2026-10-21 10:14:20 IST\n"
                "ActiveEnterTimestampMonotonic=123456" for unit in boot.UNITS)
        if "--since" in cmd:
            return ""
        if not tts_loading:
            return ""
        t0 = time.time() - 30
        recs = [
            {"MESSAGE": "[lite-tts] INFO loading qiqi (dtype=float16)",
             "PRIORITY": "6",
             "__REALTIME_TIMESTAMP": str(int(t0 * 1e6))},
            {"MESSAGE": "INFO   gpt=/x/qiqi.ckpt", "PRIORITY": "6",
             "__REALTIME_TIMESTAMP": str(int((t0 + 10) * 1e6))},
            {"MESSAGE": "INFO   sovits=/x/qiqi.pth", "PRIORITY": "6",
             "__REALTIME_TIMESTAMP": str(int((t0 + 20) * 1e6))},
        ]
        return "".join(json.dumps(r) + "\n" for r in recs)

    monkeypatch.setattr(boot, "_run", run)

    class _Store:
        def get(self, key, default=None):
            return _STATS if key == "stats" else default

        def sample_age(self, key):
            return 0.

    monkeypatch.setattr(boot, "STORE", _Store())


def test_the_boot_frame_matches_the_kit(monkeypatch):
    """The frame: columns, glyphs, colours, bars, chips."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    _fake(monkeypatch, tts_loading=True)
    kit = _cells(KIT.read_text(encoding="utf-8"))

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.5)
            await pilot.press("b")
            await pilot.pause(0.8)
            assert isinstance(app.screen, BootScreen)
            return _cells(app.export_screenshot())
    ours = asyncio.run(run())

    # the six row names, in the kit's order, on the kit's columns
    for row, name in ((25, "llama.cpp"), (26, "parakeet asr"),
                      (27, "wake words"), (28, "gsv_lite tts"),
                      (30, "vad"), (31, "microphone")):
        expected = "granite asr" if name == "parakeet asr" else name
        assert _line(ours, row, 37, 53) == expected.ljust(16), (
            f"row {row} name: {_line(ours, row, 37, 53)!r}")
        assert _line(kit, row, 37, 53).strip() == name, "kit moved?"

    # The original SVG defines positions. The theme defines the colors
    # of each measured state, including the progress bar and muted track.
    from . import theme
    colors = theme.palette(theme.STARLIGHT_NIGHT_THEME)
    glyph_styles = {
        glyph: colors[role].lower() + ";font-weight: bold"
        for glyph, role in (("✓", "mint"), ("◌", "lav"), ("·", "faint"))
    }
    for row in (25, 26, 27, 28, 30, 31):
        glyph, fill = ours[(row, 34)]
        assert glyph in glyph_styles, f"row {row} glyph {glyph!r}"
        assert fill == glyph_styles[glyph], f"row {row} glyph colour"
    # the loading voice is the kit's run row
    assert ours[(28, 34)][0] == "◌", "the run row's glyph"
    assert ours[(28, 37)][1] == colors["text"].lower() + ";font-weight: bold", (
        "the run row's name is bold")

    # The service label changed since the original kit. The detail must
    # still start in the next column with no overlap or extra padding.
    for row in (25, 26, 27, 28, 30, 31):
        assert _line(ours, row, 53, 54).strip(), f"row {row} detail column"

    # the run row's bar starts under the DETAIL column (53) and its
    # percentage lands in the seconds column (109)
    bar_row = 29
    assert ours[(bar_row, 53)][0] == "█", "the run bar starts at 53"
    assert ours[(bar_row, 53)][1] == colors["lav"].lower(), "run color"
    assert kit[(bar_row, 53)][0] == "█", "the kit's run bar moved"
    assert "%" in _line(ours, bar_row, 109, 117), "the percent column"
    assert "%" in _line(kit, bar_row, 109, 117), "the kit's percent column"

    # the ready bar: mint fill on the line-coloured track, and the
    # readout right-aligned at the frame's edge in both. (The kit's
    # readout is 22 cells — "3 of 6 ready · 7.6 s" — and ours is 26 —
    # "3 of 6 ready · up 14h57m" — so our bar gives the four extra
    # cells to the bar instead of letting the sentence run off the
    # frame. Same right edge, nothing clipped.)
    ready = 33
    assert ours[(ready, 33)][0] == "█", "the ready bar starts at 33"
    assert ours[(ready, 33)][1] == colors["mint"].lower(), "ready color"
    assert kit[(ready, 33)][1] == "#7ee0a8", "the kit's ready bar is mint"
    track = [c for c in range(33, 95) if ours[(ready, c)][0] == "━"]
    assert track, "the ready bar's track"
    assert ours[(ready, track[0])][1] == colors["line"].lower(), "track color"
    # the frame's right edge is the same for both
    assert ours[(ready, 116)][0] != " ", "our readout ends at 116"
    assert kit[(ready, 116)][0] != " ", "the kit's readout ends at 116"
    assert re.search(r"\d+ of 6 ready · up [\dhms]+$",
                      _line(ours, ready, 60, 117)), (
        f"our readout: {_line(ours, ready, 60, 117)!r}")
    assert re.search(r"\d+ of 6 ready · [\d.]+ s$",
                      _line(kit, ready, 60, 117)), "the kit's readout"

    # the subtitle names the MACHINE, the kit's shape: "local voice
    # assistant · arch · rtx 3050" — the distro and the card, read off
    # this host, not a mock and not the persona
    sub = _line(ours, 22, 0, 150).strip()
    assert sub.startswith("local voice assistant · "), sub
    assert len(sub.split(" · ")) == 3, f"the kit's shape: {sub!r}"

    # the wordmark: the kit's flat tracked letters under the ✦ row
    assert _line(ours, 20, 60, 90) == _line(kit, 20, 60, 90), "the ✦ row"
    assert _line(ours, 21, 60, 90) == _line(kit, 21, 60, 90), "the wordmark"
    assert _line(ours, 21, 60, 90).strip() == "s t a r l i g h t"

    # the chip row: the kit's own two chips, in the kit's columns
    assert _line(ours, 35, 40, 110) == _line(kit, 35, 40, 110), (
        f"the chip row: ours {_line(ours, 35, 40, 110)!r} "
        f"kit {_line(kit, 35, 40, 110)!r}")
    assert "skip — start with what's ready" in _line(ours, 35)
    assert "boot log" in _line(ours, 35)
