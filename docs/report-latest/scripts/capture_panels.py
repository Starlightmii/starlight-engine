"""Capture live (non-frozen) SVG screenshots of every tui4 panel.

Run:  PYTHONPATH=$PWD /opt/starlight-venvs/moonlight-v2/bin/python /tmp/opencode/live_shots.py
Writes docs/report-latest/screenshots/<page>.svg from the running app,
reading the live store (real services: voice loop, TTS, LLM, ASR).
"""
import asyncio
import os
import sys

sys.path.insert(0, "/home/starlight/Projects/starlight")

from engines.voice.tui4.app import StarlightApp  # noqa: E402

PAGES = [
    ("01-dash", "f1"),
    ("02-chat", "f2"),
    ("03-workers", "f3"),
    ("04-miclab", "f4"),
    ("05-settings", "f5"),
    ("06-doctor", "f6"),
    ("07-memory", "f7"),
    ("08-stt", "f8"),
]
OUT = "/home/starlight/Projects/starlight/docs/report-latest/screenshots"


async def main() -> None:
    app = StarlightApp(no_login=True)
    async with app.run_test(size=(120, 40)) as pilot:
        await asyncio.sleep(4.0)  # let the poller fill the store
        await pilot.pause()
        for name, key in PAGES:
            await pilot.press(key)
            await asyncio.sleep(0.8 if key != "f8" else 0.5)
            await pilot.pause()
            svg = app.export_screenshot()
            path = os.path.join(OUT, f"{name}.svg")
            with open(path, "w") as f:
                f.write(svg)
            print("saved", path, len(svg))
        await pilot.press("escape")


if __name__ == "__main__":
    asyncio.run(main())
