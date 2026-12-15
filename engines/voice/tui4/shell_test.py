"""The shell's backdrop must stay BEHIND the pages.

The live app — the one with the login gate — keeps the starfield
visible: it is the environment the pages sit on. An absolutely
positioned widget paints ABOVE its in-flow siblings (the CSS rule
Textual follows), so the shader covered every page and the live app
showed a starfield where the panels should be. The layers rule in
theme.tcss makes the order explicit: `backdrop` < `default`.

This is a shell-level gate, not a page gate: it renders the real app
with the shader switched on and asserts the page's own text is painted.

Run: /opt/starlight-venvs/moonlight-v2/bin/python -m pytest \
        engines/voice/tui4/shell_test.py -q
"""
from __future__ import annotations

import asyncio
import os

os.environ.setdefault("TUI4_FROZEN", "1")

from engines.voice.tui4.app import StarlightApp  # noqa: E402


def _text(svg: str) -> str:
    """The SVG's text, with the non-breaking spaces normalised."""
    return svg.replace("&#160;", " ")


def test_the_backdrop_stays_behind_the_pages():
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.6)
            # the live app keeps the shader visible behind the login gate
            app.query_one("#page-fx").display = True
            app.action_page("settings")
            await pilot.pause(1.2)
            svg = app.export_screenshot()
            text = _text(svg)
            assert "/ filter settings" in text, "the filter field is not painted"
            assert "AUDIO" in text, "the settings form is not painted"
    asyncio.run(run())


def test_the_dash_backdrop_does_not_hide_the_orb():
    """The dash's cards must paint over the backdrop too."""
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.6)
            app.query_one("#page-fx").display = True
            await pilot.pause(1.0)
            text = _text(app.export_screenshot())
            assert "TURNS" in text, "the dash tiles are not painted"
    asyncio.run(run())
