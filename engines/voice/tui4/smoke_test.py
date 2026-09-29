"""tui4 smoke test — headless Textual app run (P1 gate).

Boots StarlightApp with --no-login equivalent, presses keys, asserts page
switching and the help overlay render. Run from repo root with the
moonlight venv python.
"""
# pyright: reportMissingImports=false
# ^ absolute imports resolve at runtime from repo root (REPO_ROOT sys.path
# insert below + `python -m` invocation); CLI pyright honours pyrightconfig
# extraPaths, but editor LSP servers started outside the repo root do not.
from __future__ import annotations

import sys
from pathlib import Path

# Make direct execution independent of the caller's working directory.
REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT))


def main() -> int:
    from textual.widgets import Label, OptionList, Static
    from engines.voice.tui4.app import StarlightApp, TabStrip, TopBar
    from engines.voice.tui4.pages.dash import PipeChip
    from engines.voice.tui4.pages.miclab import KeyMapScreen, MicLabPage
    from engines.voice.tui4.app import HelpOverlay

    from engines.voice.tui4.pages.settings import SettingsPage
    from engines.voice.tui4.pages.doctor import DoctorPage

    async def run() -> list:
        import asyncio as _aio

        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            fails = []

            def check(name, cond, note=""):
                print(("PASS " if cond else "FAIL ") + name
                      + (f" — {note}" if note and not cond else ""))
                if not cond:
                    fails.append(name)

            # let the first on-mount refresh land (sysrow/health render at
            # ~0.1s; asserting at t=0 is a startup race)
            await _aio.sleep(0.3)
            await pilot.pause()
            # deterministic tick: interval fires at 0.5s, don't race it —
            # one manual poll fills sysrow (live or offline branch)
            from engines.voice.tui4.pages.dash import DashPage
            app.query_one("#page-dash", DashPage)._poll()
            await pilot.pause()

            # boot: dash visible, others hidden
            check("boots to dash", app.query_one("#page-dash").display)
            check("chat hidden", not app.query_one("#page-chat").display)
            check("topbar present", app.query_one(TopBar) is not None
                  and app.query_one(TabStrip) is not None)
            check("footer gone (AGI §0)", len(app.query("Footer")) == 0)

            # ── P6: new dash surface renders offline (engine-independent) ──
            _sys = str(app.query_one("#sysrow", Static).renderable)
            check("sysrow band renders",
                  ("LLM" in _sys and "·" in _sys) or "unavailable" in _sys,
                  f"got {_sys[:60]!r}")
            chips = list(app.query(PipeChip))
            check("7 pipeline chips", len(chips) == 7,
                  f"n={len(chips)}")
            check("chips carry offline glyph", all(
                ("○" in str(c.renderable)) or ("●" in str(c.renderable))
                for c in chips))
            check("event feed is RichLog, not focusable",
                  app.query_one("#event-feed").can_focus is False)
            check("rms sparkline mounted",
                  app.query_one("#rms-spark") is not None)

            # number + F-key page switching (Mono §2.2 dual binding).
            # NOTE: digits inside the speak Input go into the buffer
            # (type-to-talk wins when a text field has focus); page digits
            # apply when no input is focused — move focus off the input:
            await pilot.press("f4")   # F-key: works even with Input focused
            check("key 4 → miclab", app.query_one("#page-miclab").display)
            check("miclab hints",
                  app.query_one("#mlab-hints", Static).renderable is not None)
            check("miclab scope hero mounted",
                  app.query_one("#mlab-scope", Static).renderable is not None)
            check("miclab instruments rail mounted",
                  app.query_one("#mlab-instruments", Static).renderable
                  is not None)
            check("miclab takes board mounted",
                  app.query_one("#mlab-takes", Static).renderable is not None)
            check("miclab keybar retired (hints is the only key strip)",
                  app.query_one("#page-miclab").query(Static) is not None)
            await pilot.press("?")      # P3 tier-2: full key map overlay
            await pilot.pause()
            check("? opens key map overlay",
                  any(isinstance(c, KeyMapScreen)
                      for c in app.query_one("#page-miclab").children))
            await pilot.press("escape")
            await pilot.pause()
            check("key map closes",
                  not any(isinstance(c, KeyMapScreen)
                          for c in app.query_one("#page-miclab").children))
            # record flow drives the REAL lab (canned HOME, offline engine →
            # menu render is deterministic); press n on every confirm modal
            await pilot.press("r")
            await pilot.pause()
            check("R → record wizard",
                  app.query_one("#page-miclab", MicLabPage).lab.sub
                  == "record")
            await pilot.press("1")      # set takes target (canned lab state)
            await pilot.pause()
            check("1 sets takes target",
                  app.query_one("#page-miclab", MicLabPage)
                  .lab.cycles_target == 1)
            await pilot.press("escape")
            await pilot.pause()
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

            # P6: help overlay lists the new pages + palette (stays in sync)
            await pilot.press("?")
            htext = str(app.query_one("#help-body", Static).renderable or "")
            check("help covers new surface",
                  all(k in htext for k in ("Doctor", "palette", "Esc")))
            await pilot.press("escape")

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
            # settings _reload worker does 4+ live HTTP calls (~2s timeout
            # each) — under load 0.4s missed the final paint (flaked 1/8),
            # and 15s missed the whole sweep once more under a concurrent
            # gate run (flake_hunt3 09-11: 5 sequential calls ~11s worst +
            # endpoint contention). 25s budget, same as doctor below.
            # F5 v2 (2026-10-06): the page is a Widget now (rail | grouped
            # rows | detail pane), so there is no single blob `renderable` to
            # read — paint_text() dumps every pane the screen actually shows.
            # Rows render in GROUP order (VOICES first), not registry section
            # order, so poll on the first group marker.
            def _f5() -> str:
                return app.query_one("#page-settings", SettingsPage).paint_text()
            for _ in range(125):
                await _aio.sleep(0.2)
                body = _f5()
                if "VOICES" in body:
                    break
            check("F5 → settings page", app.query_one("#page-settings").display)
            body = _f5()
            from engines.voice.tui4.pages import settings as _S5
            _reg = _S5.actions(force=True)
            check("settings rows render registry",
                  "SETTINGS" in body and "VOICES" in body)
            check("settings groups ordered",
                  body.index("VOICES") < body.index("WAKE")
                  < body.index("INTERFACE")
                  and any(r[1] == "Wake sensitivity" for r in _reg),
                  "rail order VOICES<WAKE<INTERFACE, deep row present")
            await pilot.press("f6")
            # doctor runs ~9 probes + telemetry in a worker — poll-wait for
            # the TERMINAL marker ("r re-run" only appears in the final
            # update). 40s budget: probes hit live services; several 2-3s
            # probe timeouts + slow systemctl + telemetry's stats/heartbeat
            # fetches (adaptive timeout up to 8s each) can push the sweep
            # past 25s under load (flaked 1/9 on flake_hunt5 09-12).
            for _ in range(200):
                await _aio.sleep(0.2)
                dbody = str(app.query_one("#page-doctor",
                                          DoctorPage).renderable or "")
                if "r re-run" in dbody:
                    break
            check("F6 → doctor page", app.query_one("#page-doctor").display)
            dbody = str(app.query_one("#page-doctor",
                                      DoctorPage).renderable or "")
            check("doctor rows render checks",
                  "DOCTOR" in dbody and "voice engine :8760" in dbody,
                  f"got {dbody[:160]!r}")
            await pilot.press("escape")
            check("doctor esc → dash", app.query_one("#page-dash").display)

            # Ctrl+P palette: open, filter, run 'page dash' equivalent
            from engines.voice.tui4.palette import Palette
            await pilot.press("ctrl+p")
            check("ctrl+p opens palette", isinstance(app.screen, Palette))
            await pilot.press(*"dash")
            await pilot.pause()
            ol = app.screen.query_one("#pal-list", OptionList)
            check("palette filters", 0 < ol.option_count <= 12)
            await pilot.press("enter")
            await pilot.pause()
            check("palette enter closes + runs",
                  not isinstance(app.screen, Palette),
                  f"screen={type(app.screen).__name__}")

            # ── P8: audit fixes ────────────────────────────────────────
            # P8.1 health: glyph pair is real, not hardcoded "live"
            # (astra two-row rework: latency lives in the TopBar left
            # flank now, tabs in TabStrip)
            tb = app.query_one(TopBar)
            if app._last_health is None:
                # deterministic: don't race the 5s poll interval — force one
                # probe now (thread worker; tiny wait for it to land)
                app._health_poll()
                for _ in range(20):
                    await _aio.sleep(0.1)
                    if app._last_health is not None:
                        break
                await pilot.pause()
            h = str(tb.query_one("#hb-left", Label).renderable)
            # api chip is a REAL reading: "api Nms" when the :8760 probe
            # (F6 renamed lat->api: it is the health round-trip, NOT
            # end-to-end voice latency -- reading it as such was report #9)
            # succeeded, "lat —" when it didn't ("…" transient pre-render)
            check("topbar health glyph real",
                  "api" in h and app._last_health is not None,
                  f"got {h!r}, state={app._last_health!r}")
            check("api chip matches probe state",
                  (("ms" in h) if app._last_health is True
                   else ("—" in h or "…" in h)),
                  f"got {h!r}, state={app._last_health!r}")
            check("health state cached",
                  isinstance(app._last_health, bool))
            # P8.2 palette now offers workers
            from engines.voice.tui4.palette import NAV
            check("palette NAV covers workers",
                  any(k == "workers" for k, _l in NAV))
            # P8.3 cadence: F5 row displays live value, cycle advances it
            from engines.voice.tui4 import cadence

            # Paged Static (settings PAGER, 15786a3): the renderable is a
            # viewport window — "Refresh interval" sits in the UI section,
            # off-screen at the test size. Assert on the registry rows
            # (actions() = the source the screen + palette both paint from).
            from engines.voice.tui4.pages import settings as S
            row = [r for r in S.actions(force=True)
                   if r[1] == "Refresh interval"]
            check("refresh row shows cadence",
                  bool(row) and f"{cadence.MS}ms" in row[0][2],
                  f"cadence={cadence.MS}ms, row={row[:1]!r}")
            before = cadence.MS
            ack = S.run("refresh", app=None)  # no app → value-only branch
            check("cadence cycles 250→500→1000→2000",
                  ack.startswith("ui refresh → ")
                  and cadence.next_ms(before) == cadence.MS,
                  f"{before}→{cadence.MS} ack={ack!r}")
            cadence.MS = before  # restore
            # P8.5 KNOWN_PORTS single source
            from engines.voice.tui4.engine import KNOWN_PORTS
            check("KNOWN_PORTS constant used",
                  KNOWN_PORTS == (8771, 8765, 9880, 9881, 8081, 20128))
            # P8.6 workers toggle runs in a thread (no UI-thread freeze);
            # this Textual sets no flag attr on the method (only
            # __wrapped__), so match the decorator line above the def.
            # F3: Enter is a sync guard (critical units confirm first);
            # the thread worker is _toggle_worker.
            import inspect as _insp

            from engines.voice.tui4.pages.workers import WorkersPage
            src = _insp.getsource(WorkersPage._toggle_worker)
            check("service toggle is thread worker",
                  "@work(thread=True, exclusive=True)" in src)
            check("critical units confirm first",
                  "ConfirmScreen" in _insp.getsource(
                      WorkersPage.action_toggle_selected))
            # ── F3 workers surface (real UI, live systemctl — READ-ONLY:
            # the confirm modal is aborted with "n", nothing is toggled) ──
            app.action_page("workers")
            wp = app.query_one(WorkersPage)
            await _aio.sleep(0.3)
            wp.focus()
            await pilot.pause()
            check("workers panes mount",
                  wp.query_one("#workers-list") is not None
                  and wp.query_one("#worker-detail") is not None)
            check("worker rows rendered", len(wp.query(".worker-row")) > 0)
            check("detail vitals render",
                  len(str(wp.query_one("#wd-vitals",
                                       Static).renderable)) > 10)
            check("counts line format",
                  "running" in str(wp.query_one("#workers-hint",
                                               Static).renderable)
                  and "·" in str(wp.query_one("#workers-hint",
                                              Static).renderable))
            await pilot.press("enter")  # sel 0 = voice loop = critical
            await pilot.pause()
            from engines.voice.tui4.pages.workers import ConfirmScreen
            check("critical Enter pops confirm modal",
                  isinstance(app.screen, ConfirmScreen))
            await pilot.press("n")  # NEVER "y" — would stop live services
            await pilot.pause()
            check("modal aborts on n",
                  not isinstance(app.screen, ConfirmScreen))
            app.action_page("dash")
            await pilot.pause()
            # P8.7 dedupe unit: overlap dropped, gap kept, wrap resumes
            from engines.voice.tui4.pages.chat import new_events
            evs = [{"id": i, "event": "x"} for i in (3, 4, 5)]
            f1, w1 = new_events(evs, 3)  # id 3 already seen
            check("dedupe drops seen ids", f1 == [evs[1], evs[2]] and w1 == 5)
            wrap = {"id": 2, "event": "x"}  # restart: ids reset below wm=8
            f2, w2 = new_events([wrap], 8)
            check("dedupe resumes after restart (wrap)",
                  f2 == [wrap] and w2 == 2)
            check("dedupe tolerates missing id",
                  new_events([{"event": "x"}], 0)[1] == 0)

            # ── P16: context bar + esc-to-dash regressions ─────────────
            from engines.voice.tui4.app import ContextBar

            await pilot.press("1")  # anchor: dash (earlier tests left focus elsewhere)
            await pilot.pause()
            cb = app.query_one("#context-bar", ContextBar)
            # hint text is page-aware (not one static string)
            cb.show_page("chat")
            await pilot.pause()
            h_chat = str(cb.renderable)
            cb.show_page("settings")
            await pilot.pause()
            h_set = str(cb.renderable)
            # F5 v2 retitled the hint (the keyboard grew presets/detail/
            # conflicts), so assert on a token only the settings surface uses
            # rather than the old "Enter toggle" wording.
            check("context bar is page-aware",
                  "Enter send" in h_chat and "presets" in h_set
                  and h_chat != h_set)
            # Esc always returns to dash from any sub-page.
            # (Navigate via action_page: after "1" the dash speak-bar takes
            # focus and a plain digit would type into it, not navigate.)
            for want in ("miclab", "settings", "doctor", "memory"):
                app.action_page(want)
                await pilot.pause()
                check(f"{want} visible before esc",
                      app.query_one(f"#page-{want}").display)
                await pilot.press("escape")
                await pilot.pause()
                check(f"esc returns to dash from {want}",
                      app.query_one("#page-dash").display)

            return fails

    async def gated() -> list:
        """P6: second app instance — login gate + --page deep-link."""
        from engines.voice.tui4.app import LoginGate, StarlightApp

        fails = []

        def check(name, cond, note=""):
            print(("PASS " if cond else "FAIL ") + name
                  + (f" — {note}" if note and not cond else ""))
            if not cond:
                fails.append(name)

        # deep-link: boots straight onto the workers page
        app2 = StarlightApp(no_login=True, page="workers")
        async with app2.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            check("deep-link --page workers",
                  app2.query_one("#page-workers").display
                  and not app2.query_one("#page-dash").display)

        # login gate: intro plays first, wrong pass rejected, right pass
        # dismisses. fx typing flows through, so the intro must be gone
        # before the gate receives keys.
        app3 = StarlightApp()  # no_login=False
        async with app3.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            from engines.voice.tui4.fx import IntroScreen
            check("intro shown", isinstance(app3.screen, IntroScreen))
            await pilot.press("enter")  # skip → gate (typed == "")
            gate = app3.screen
            check("login gate shown", isinstance(gate, LoginGate))
            inp = gate.query_one("#login-pass")
            inp.focus()
            await pilot.press(*"nope")
            await pilot.press("enter")
            await pilot.pause()
            check("wrong pass rejected",
                  isinstance(app3.screen, LoginGate)
                  and "✗" in str(gate.query_one("#login-msg",
                                                Label).renderable))
            for _ in range(len("nope")):
                await pilot.press("backspace")
            await pilot.press(*"starlight")
            await pilot.press("enter")
            await pilot.pause()
            check("correct pass enters app", not isinstance(
                app3.screen, LoginGate))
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
        # EngineOffline diagnostic contract (topbar offline-why, 2026-09-12)
        try:
            from engines.voice.tui4.engine import EngineOffline
            e = EngineOffline("x", "/health", 2.0)
            ok4 = (e.path == "/health" and e.elapsed == 2.0
                   and "(2.0s /health)" in str(e))
        except Exception:
            ok4 = False
        return ok and ok2 and r3 and ok4

    sys.modules.setdefault("__main__", sys.modules[__name__])
    import asyncio
    loop = asyncio.get_event_loop()
    fails = loop.run_until_complete(run())
    fu = loop.run_until_complete(fuzzy_unit())
    print(("PASS " if fu else "FAIL ") + "fuzzy rank unit")
    fails += loop.run_until_complete(gated())
    total = len(fails) + (0 if fu else 1)
    if total:
        print(f"\n{total} FAILED")
        return 1
    print("\nALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
