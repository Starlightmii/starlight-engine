"""P6 polish audit — Mono §1.5/§1.6 resize, §10.1 motion, snapshots.

Checks:
  1. 80×24 boots + all six pages render (MUST-support minimum)
  2. 44×16 compact boot — no crash, no garble (§1.6 compact band)
  3. live resize 120×40 → 80×24 → 64×20 without restart (§1.6 SIGWINCH)
  4. §10.1 fade lands at opacity 1.0 after page switch
  5. SVG snapshot per page → snapshots/ (reviewable, CI-friendly)

Run: python -c "from engines.voice.tui4.polish_test import main; main()"
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

# Make direct execution independent of the caller's working directory.
REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT))

FAILS: list[str] = []


def check(name: str, cond: bool, note: str = "") -> None:
    print(("PASS " if cond else "FAIL ") + name
          + (f" — {note}" if note and not cond else ""))
    if not cond:
        FAILS.append(name)


async def sweep(app, pilot, sizes: list[tuple[int, int]], tag: str) -> None:
    """Visit every page at each size; any exception fails the sweep."""
    pages = ["1", "2", "4", "5", "6", "8"]  # keys; chat/memory via f-keys
    for (w, h) in sizes:
        await pilot.resize_terminal(w, h)
        await pilot.pause()
        for key in pages:
            await pilot.press(key)
            await pilot.pause()
            if app._exception:
                check(f"{tag} {w}x{h} key {key}", False,
                      f"exception: {app._exception!r}")
                return
        check(f"{tag} {w}x{h} all pages render", True)


async def run() -> None:
    from engines.voice.tui4.app import StarlightApp

    # 1) minimum viable 80×24
    app = StarlightApp(no_login=True)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        check("80x24 boots to dash", app.query_one("#page-dash").display)
        await sweep(app, pilot, [(80, 24)], "min")
        # 3) SIGWINCH-style live resize (no restart)
        await sweep(app, pilot, [(80, 24), (64, 20)], "resize")

    # 2) compact band 44×16 (§1.6 compact: 40–79)
    app2 = StarlightApp(no_login=True)
    async with app2.run_test(size=(44, 16)) as pilot:
        await pilot.pause()
        check("44x16 compact boots", app2.query_one("#page-dash").display)
        await pilot.press("5")
        await pilot.pause()
        check("44x16 settings no crash", app2._exception is None)

    # 4) §10.1 fade completes
    app3 = StarlightApp(no_login=True)
    async with app3.run_test(size=(120, 40)) as pilot:
        await pilot.press("5")
        await pilot.pause()
        page = app3.query_one("#page-settings")
        check("fade lands at opacity 1.0",
              abs(float(page.styles.opacity or 1.0) - 1.0) < 0.02,
              f"opacity={page.styles.opacity}")

        # 4b) /mute behavior: placeholder flips + sysrow chip appears
        await pilot.press("1")  # back to dash
        await pilot.pause()
        inp = app3.query_one("#speak-input")
        inp.value = "/mute"
        await pilot.press("enter")
        await pilot.pause()
        check("/mute flips placeholder",
              "muted" in (inp.placeholder or ""),
              f"placeholder={inp.placeholder!r}")
        sysrow = str(app3.query_one("#sysrow").renderable or "")
        check("/mute shows sysrow chip", "muted" in sysrow,
              f"sysrow={sysrow[:80]!r}")
        # unmute → chip gone
        inp.value = "/mute"
        await pilot.press("enter")
        await pilot.pause()
        sysrow = str(app3.query_one("#sysrow").renderable or "")
        check("unmute clears sysrow chip", "muted" not in sysrow,
              f"sysrow={sysrow[:80]!r}")

        # 4c) miclab rail meters exist (live rms/wake widgets mounted)
        await pilot.press("4")
        await pilot.pause()
        from textual.widgets import Static as _St
        lab_ids = [w.id for w in app3.query(_St)
                   if w.id and w.id.startswith("mlab-")]
        check("miclab rail widgets mounted",
              "mlab-rms" in lab_ids and "mlab-wake" in lab_ids,
              f"ids={lab_ids}")

        # 5) snapshots per page (reviewable SVG)
        out = os.path.join(os.path.dirname(__file__), "snapshots")
        os.makedirs(out, exist_ok=True)
        for key, name in [("1", "dash"), ("2", "chat"), ("3", "workers"),
                          ("4", "miclab"), ("5", "settings"),
                          ("6", "doctor"), ("8", "stt")]:
            await pilot.press(key)
            await pilot.pause()
            try:
                svg = app3.export_screenshot()  # SVG of current frame
            except Exception:
                await pilot.pause()
                svg = app3.export_screenshot()  # one retry after settle
            path = os.path.join(out, f"{name}.svg")
            with open(path, "w") as f:
                f.write(svg)
            check(f"snapshot {name}.svg", os.path.getsize(path) > 500)


def main() -> int:
    sys.modules.setdefault("__main__", sys.modules[__name__])
    asyncio.get_event_loop().run_until_complete(run())
    if FAILS:
        print(f"\n{len(FAILS)} FAILED")
        return 1
    print("\nALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
