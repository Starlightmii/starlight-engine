"""tui4 live check — real pages against the real machine (no mocks).

Verifies: dash polls the real engine :8760 (pipeline chips, listen panel,
event feed all populate); workers reads real systemd units; chat page mounts.
"""
import asyncio
import sys

_sleep = asyncio.sleep

sys.path.insert(0, ".")


def main() -> int:
    from engines.voice.tui4.app import StarlightApp
    from engines.voice.tui4.pages.dash import DashPage, EventFeed
    from engines.voice.tui4.pages.dash import ListenPanel
    from textual.widgets import Static

    async def run() -> list:
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            fails = []

            def check(name, cond, note=""):
                print(("PASS " if cond else "FAIL ") + name
                      + (f" — {note}" if note and not cond else ""))
                if not cond:
                    fails.append(name)

            await pilot.pause()
            dash = app.query_one("#page-dash", DashPage)
            # poll until the state machine has settled (service may still be
            # initializing right after a restart — startup race flake)
            for _ in range(15):
                dash._poll()
                await pilot.pause()
                body = app.query_one("#listen-panel", ListenPanel)._render_body
                if any(s in body for s in ("LISTENING", "SPEAKING",
                                           "HEARING", "RECORDING")):
                    break
                await _sleep(0.4)

            # pipeline chips: 7 real widgets, engine live marks the first
            chips = list(app.query("PipeChip"))
            check("pipeline chips rendered", len(chips) == 7
                  and all("MIC" == c._label or c._label for c in chips))
            mic = app.query_one("#chip-mic")
            check("chips show engine live (● not ○)",
                  mic.has_class("-active")
                  and str(mic.renderable).startswith("●"))

            # sysrow: all-parameters strip populated with real telemetry
            sysrow = str(app.query_one("#sysrow").renderable)
            check("sysrow telemetry", ":8765" in sysrow and "GPU" in sysrow)

            # sparkline mounted with real RMS data
            check("rms sparkline has data",
                  len(app.query_one("#rms-spark").data) > 0)

            # listen panel has state + meta + wake bars
            body = app.query_one("#listen-panel", ListenPanel)._render_body
            check("listen panel state line", "LISTENING" in body
                  or "SPEAKING" in body or "HEARING" in body,
                  f"body[:90]={body[:90]!r}")
            check("wake bars present", "moonlight" in body
                  and "zero_two" in body)

            # event feed actually updated (v1 regression: computed, not set)
            feed = app.query_one("#event-feed", EventFeed)
            check("event feed populated", len(feed.lines) > 0)

            # workers page: refresh against real systemd
            app.action_page("workers")
            await pilot.pause()
            rows = [app.query_one(f"#w-{i}", Static) for i in range(5)]
            rendered = all(w.renderable for w in rows)
            check("workers rows rendered", rendered)
            row0 = str(rows[1].renderable)
            check("voice loop row shows state",
                  "starlight-voice-loop" in row0 and
                  ("active" in row0 or "running" in row0))

            # chat page mounts with input focusable
            app.action_page("chat")
            await pilot.pause()
            check("chat page focused",
                  app.focused is not None and
                  app.focused.id in ("chat-input", "page-chat"))

            return fails

    fails = asyncio.run(run())
    print(f"\n{'ALL PASS' if not fails else 'FAILURES: ' + str(fails)}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
