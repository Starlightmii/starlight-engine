"""tui4 smoke test — headless Textual app run (P1 gate).

Boots StarlightApp with --no-login equivalent, presses keys, asserts page
switching and the help overlay render. Run from repo root with the
moonlight venv python.
"""
from __future__ import annotations

import sys

sys.path.insert(0, ".")


def main() -> int:
    from engines.voice.tui4.app import StarlightApp

    async def run() -> list:
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            fails = []

            def check(name, cond, note=""):
                print(("PASS " if cond else "FAIL ") + name
                      + (f" — {note}" if note and not cond else ""))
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

            # ── P5: F5 settings, F6 doctor, Ctrl+P palette ────────────
            app.query_one("#page-dash").focus()
            await pilot.pause()
            await pilot.press("f5")
            import asyncio as _aio
            await _aio.sleep(0.4)  # let the settings worker thread land
            check("F5 → settings page", app.query_one("#page-settings").display)
            body = str(app.query_one("#page-settings").renderable or "")
            check("settings rows render registry",
                  "SETTINGS" in body and "Wake sensitivity" in body)
            await pilot.press("f6")
            # doctor runs ~9 probes in a worker thread — poll-wait instead
            # of a fixed sleep (fixed 3.2s flaked when /stats got heavier)
            for _ in range(50):
                await _aio.sleep(0.2)
                dbody = str(app.query_one("#page-doctor").renderable or "")
                if "voice engine :8760" in dbody and " …" not in dbody:
                    break
            check("F6 → doctor page", app.query_one("#page-doctor").display)
            dbody = str(app.query_one("#page-doctor").renderable or "")
            check("doctor rows render checks",
                  "DOCTOR" in dbody and "voice engine :8760" in dbody)
            await pilot.press("escape")
            check("doctor esc → dash", app.query_one("#page-dash").display)

            # Ctrl+P palette: open, filter, run 'page dash' equivalent
            from engines.voice.tui4.palette import Palette
            await pilot.press("ctrl+p")
            check("ctrl+p opens palette", isinstance(app.screen, Palette))
            await pilot.press(*"dash")
            await pilot.pause()
            ol = app.screen.query_one("#pal-list")
            check("palette filters", 0 < ol.option_count <= 12)
            await pilot.press("enter")
            await pilot.pause()
            check("palette enter closes + runs",
                  not isinstance(app.screen, Palette),
                  f"screen={type(app.screen).__name__}")
            return fails

    async def fuzzy_unit() -> bool:
        from engines.voice.tui4 import fuzzy
        cands = ["Wake words", "Wake sensitivity", "Mic input",
                 "Speak test (qiqi)"]
        r = fuzzy.rank("wake", cands)
        ok = r[0] == 0 and r[1] == 1          # prefix beats word-boundary? no:
        # 'Wake words' prefix(0), 'Wake sensitivity' word-boundary(1)
        r2 = fuzzy.rank("mic", cands)
        ok2 = r2[0] == 2
        r3 = fuzzy.rank("zzz", cands) == []
        return ok and ok2 and r3

    from textual.widgets import Static
    from engines.voice.tui4.app import HelpOverlay
    sys.modules.setdefault("__main__", sys.modules[__name__])
    import asyncio
    fails = asyncio.get_event_loop().run_until_complete(run())
    fu = asyncio.get_event_loop().run_until_complete(fuzzy_unit())
    print(("PASS " if fu else "FAIL ") + "fuzzy rank unit")
    if fails or not fu:
        print(f"\n{len(fails) + (0 if fu else 1)} FAILED")
        return 1
    print("\nALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
