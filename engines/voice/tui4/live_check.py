"""tui4 live check — real pages against the real machine (no mocks).

Verifies: dash polls the real engine :8760 (orb state, pipeline strip,
event feed all populate; rail + gpu card carry the machine truth);
workers reads real systemd units; chat page mounts.
"""
import asyncio
import sys

_sleep = asyncio.sleep

sys.path.insert(0, ".")


def main() -> int:
    from engines.voice.tui4.app import StarlightApp
    from engines.voice.tui4.pages.dash import DashPage, EventFeed
    from engines.voice.tui4.kitwidgets import OrbCaption, PipelineStrip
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
            # Engine states by design: LISTENING / HEARING / TRANSCRIBING /
            # SPEAKING / RECORDING (command-buffer conversation window).
            STATES = ("LISTENING", "SPEAKING", "HEARING", "RECORDING",
                      "TRANSCRIBING")
            cap_body = ""
            for _ in range(15):
                dash._poll()
                await pilot.pause()
                cap = app.query_one("#orb-cap", OrbCaption)
                cap_body = str(cap.render())
                if any(s in cap_body for s in STATES):
                    break
                await _sleep(0.4)

            # pipeline strip: one widget, the live stage is lit — engine up
            # means the mic stage is live (position pill `◉ mic`), never all
            # seven dim
            strip = app.query_one("#pipeline", PipelineStrip)
            check("pipeline strip renders",
                  strip is not None and len(strip.STEPS) == 7)
            check("strip shows the live stage",
                  "◉" in str(strip.render()), f"strip={str(strip.render())[:70]!r}")

            # rail: services line — healthy services are quiet (`● name`),
            # a down service shows its port + the word (kit §3)
            rail = str(app.query_one("#rail", Static).renderable)
            check("rail services line",
                  "services" in rail and "voice" in rail and "asr" in rail,
                  f"rail[:90]={rail[:90]!r}")

            # gpu card has real util samples
            check("gpu spark has data",
                  len(app.query_one("#gpu-spark").data) > 0)

            # orb caption state word (verbatim engine state)
            check("orb caption state line",
                  any(s in cap_body for s in STATES),
                  f"cap[:90]={cap_body[:90]!r}")

            # the last exchange lands in the caption (you / persona rows)
            check("caption exchange rows", "you  " in cap_body,
                  f"cap[:90]={cap_body[:90]!r}")

            # event feed actually updated (v1 regression: computed, not set)
            feed = app.query_one("#event-feed", EventFeed)
            check("event feed populated", len(feed.lines) > 0)

            # workers page: refresh against real systemd
            app.action_page("workers")
            await pilot.pause()
            rows = [app.query_one(f"#w-{i}", Static) for i in range(5)]
            rendered = all(w.renderable for w in rows)
            check("workers rows rendered", rendered)
            # registry re-ordered (LOOP group first ≠ index 1) — find the
            # voice-loop row wherever it sits, don't hardcode rows[1]
            loop_row = next((str(w.renderable) for w in rows
                             if "starlight-voice-loop" in str(w.renderable)),
                            "")
            # rows speak state through the glyph (◉ live ○ idle ✗ down);
            # the word appears only for non-running states by design.
            check("voice loop row shows state",
                  bool(loop_row) and ("◉" in loop_row or "running" in loop_row
                                      or "active" in loop_row),
                  f"row={loop_row[:90]!r}")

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
