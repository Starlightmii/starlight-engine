"""tui4 smoke test — headless Textual app run (P1 gate).

Boots StarlightApp with --no-login equivalent, presses keys, asserts page
switching and the help overlay render. Run from repo root with the
moonlight venv python.
"""
from __future__ import annotations

import sys


def main() -> int:
    from engines.voice.tui4.app import StarlightApp

    async def run() -> list:
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            fails = []

            def check(name, cond):
                print(("PASS " if cond else "FAIL ") + name)
                if not cond:
                    fails.append(name)

            # boot: dash visible, others hidden
            check("boots to dash", app.query_one("#page-dash").display)
            check("chat hidden", not app.query_one("#page-chat").display)
            check("topbar present", app.query_one("#tb-title") is not None)
            check("footer present", app.query_one("Footer") is not None)

            # number + F-key page switching (Mono §2.2 dual binding).
            # NOTE: digits inside the speak Input go into the buffer
            # (type-to-talk wins when a text field has focus); page digits
            # apply when no input is focused — move focus off the input:
            await pilot.press("f4")   # F-key: works even with Input focused
            check("key 4 → miclab", app.query_one("#page-miclab").display)
            check("miclab hints",
                  app.query_one("#mlab-hints", Static).renderable is not None)
            await pilot.press("f2")
            check("F2 → chat", app.query_one("#page-chat").display)
            check("dash hidden again", not app.query_one("#page-dash").display)
            # digit bindings need focus off the chat Input; page widgets
            # are focusable now (render() returns "" so no visual crash)
            app.query_one("#page-chat").focus()
            await pilot.pause()
            await pilot.press("1")
            check("key 1 → dash", app.query_one("#page-dash").display)

            # help overlay (? tier-2 progressive disclosure) — move focus
            # off the speak Input first (typing wins when an Input holds it)
            app.query_one("#page-dash").focus()
            await pilot.pause()
            await pilot.press("?")
            check("help opens", any(
                isinstance(s, HelpOverlay) for s in app.screen_stack))
            await pilot.press("escape")
            check("help closes", not any(
                isinstance(s, HelpOverlay) for s in app.screen_stack))

            # speak input exists and accepts focus (P2 speak bar)
            await pilot.press("tab")
            check("speak input focusable",
                  app.focused is not None and
                  getattr(app.focused, "id", "") == "speak-input")
            return fails

    from textual.widgets import Static
    from engines.voice.tui4.app import HelpOverlay
    sys.modules.setdefault("__main__", sys.modules[__name__])
    import asyncio
    fails = asyncio.get_event_loop().run_until_complete(run())
    if fails:
        print(f"\n{len(fails)} FAILED")
        return 1
    print("\nALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
