"""tui4 live check — real pages against the real machine (no mocks).

Verifies: dash renders engine-offline degrade; workers reads real systemd
units; chat page mounts. Engine :8760 is intentionally NOT started.
"""
import asyncio
import sys

sys.path.insert(0, ".")


def main() -> int:
    from engines.voice.tui4.app import StarlightApp
    from engines.voice.tui4.pages.dash import DashPage, MeterCard
    from textual.widgets import Static

    async def run() -> list:
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            fails = []

            def check(name, cond):
                print(("PASS " if cond else "FAIL ") + name)
                if not cond:
                    fails.append(name)

            await pilot.pause()
            app.query_one("#page-dash", DashPage)._poll()  # deterministic tick
            await pilot.pause()

            # dashboard polled at least once (offline or live — either counts,
            # cards must show a detail string, not the initial "—")
            cards = [app.query_one(f"#{c}", MeterCard)
                     for c in ("card-mic", "card-vad", "card-wake",
                               "card-asr", "card-tts")]
            check("dash polled cards", any(c.detail != "—" for c in cards))

            # workers page: refresh against real systemd
            app.action_page("workers")
            await pilot.pause()
            rows = [app.query_one(f"#w-{i}", Static) for i in range(5)]
            rendered = all(w.renderable for w in rows)
            check("workers rows rendered", rendered)
            row0 = str(rows[1].renderable)
            check("voice loop row shows state",
                  "starlight-voice-loop" in row0 and ("inactive" in row0
                                                      or "active" in row0))

            # chat page: poll interval runs without engine
            app.action_page("chat")
            await pilot.pause()
            await pilot.pause()
            check("chat log present",
                  app.query_one("#chat-line0", Static) is not None)
            return fails

    from textual.widgets import Static  # noqa: F401 (query typing)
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
