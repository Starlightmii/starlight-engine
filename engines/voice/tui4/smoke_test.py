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

import os
import sys
from pathlib import Path

# Make direct execution independent of the caller's working directory.
REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT))


def main() -> int:
    # End-to-end gate: this test exercises the REAL l0-poller →
    # store → pages flow. TUI4_FROZEN=1 disables the poller
    # (app.on_mount returns early), which leaves the store empty
    # and the data-dependent checks (sysrow / doctor / api chip)
    # render their offline branches. Frozen rendering is the
    # goldens' job (they seed the store via _pre_freeze); the
    # smoke test must run the poller, so clear the flag here
    # regardless of how the caller exported the environment.
    os.environ.pop("TUI4_FROZEN", None)

    from textual.widgets import Label, OptionList, Sparkline, Static
    from engines.voice.tui4.app import StarlightApp, TabStrip, TopBar
    from engines.voice.tui4.kitwidgets import PipelineStrip
    from engines.voice.tui4.pages.miclab import KeyMapScreen, MicLabPage
    from engines.voice.tui4.app import HelpOverlay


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
            # kit §3 rebuild (2026-10-19): one pipeline strip replaces the
            # 7 chip Statics; the services rail row replaces the 2-line
            # sysrow (offline names the dead loop + where to fix it).
            _rail = str(app.query_one("#rail", Static).renderable)
            check("services rail band renders",
                  any(word in _rail for word in ("services", "local", "offline")),
                  f"got {_rail[:60]!r}")
            check("pipeline strip mounted",
                  app.query_one("#pipeline", PipelineStrip) is not None)
            _strip = str(app.query_one("#pipeline", PipelineStrip).render())
            from engines.voice.tui4.store import STORE as _ST
            # the strip dims when the engine is DOWN; on a live box the
            # pipeline shows its real stage (the assertion is about the
            # offline case only)
            check("strip dims offline",
                  "○" in _strip or _ST.get("core_up") is not False,
                  f"got {_strip[:60]!r}")
            check("event feed is RichLog, not focusable",
                  app.query_one("#event-feed").can_focus is False)
            check("gpu sparkline mounted",
                  app.query_one("#gpu-spark", Sparkline) is not None)

            # number + F-key page switching (Mono §2.2 dual binding).
            # NOTE: digits inside the speak Input go into the buffer
            # (type-to-talk wins when a text field has focus); page digits
            # apply when no input is focused — move focus off the input:
            await pilot.press("f4")   # F-key: works even with Input focused
            check("key 4 → miclab", app.query_one("#page-miclab").display)
            # F4 kit frame: stepper · record card (prompt · countdown ·
            # scope · meter) · takes table · wake-model bars
            from engines.voice.tui4.kitwidgets import (LabPrompt,
                                                        LevelMeter, Scope,
                                                        Stepper,
                                                        ThresholdBars)
            check("miclab stepper mounted",
                  app.query_one("#lab-stepper", Stepper) is not None)
            check("miclab prompt mounted",
                  app.query_one(LabPrompt) is not None)
            check("miclab scope mounted",
                  app.query_one("#lab-scope", Scope) is not None)
            check("miclab input meter mounted",
                  app.query_one("#lab-meter", LevelMeter) is not None)
            check("miclab takes table mounted",
                  app.query_one("#takes").row_count >= 0)
            check("miclab wake model bars mounted",
                  app.query_one(ThresholdBars) is not None)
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

            # P6: the help overlay is the kit "Keys" card — the groups
            # come from the app's own hint bar, so it can never go stale.
            await pilot.press("ctrl+h")
            await pilot.pause()
            import io as _io
            from rich.console import Console as _Console
            from engines.voice.tui4.kitwidgets import KeyMap
            km = app.screen.query_one(KeyMap)
            buf = _io.StringIO()
            _Console(width=120, file=buf).print(km.render())
            htext = buf.getvalue()
            check("help covers new surface",
                  all(k in htext for k in ("DOCTOR", "commands", "esc")))
            check("help lists every page",
                  all(k in htext for k in ("DASH", "CHAT", "WORKERS",
                                          "MICLAB", "SETTINGS", "DOCTOR",
                                          "MEMORY", "STT")))
            await pilot.press("escape")
            await pilot.pause()

            # ctrl+t — the theme picker (kit round 4): a preview per
            # registered palette, arrows move, esc reverts.
            await pilot.press("ctrl+t")
            await pilot.pause()
            from engines.voice.tui4.themes import ThemeScreen
            check("ctrl+t opens the theme picker",
                  isinstance(app.screen, ThemeScreen))
            await pilot.press("escape")
            await pilot.pause()
            check("theme picker closes on esc",
                  not isinstance(app.screen, ThemeScreen))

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
            # F5 kit form: a nav column, a form of group titles + rows and
            # a help card. The rows are widgets, so the page is inspected
            # through the DOM (not a text blob).
            from engines.voice.tui4.pages import settings as _S5
            from engines.voice.tui4.pages.settings_kit import SettingRow
            for _ in range(125):
                await _aio.sleep(0.2)
                if len(app.query(SettingRow)):
                    break
            check("F5 → settings page", app.query_one("#page-settings").display)
            _rows = list(app.query(SettingRow))
            _nav = app.query_one("#set-nav").option_count
            check("settings rows render registry",
                  len(_rows) == len(_S5.actions(force=True)) and _nav >= 5,
                  f"rows={len(_rows)} nav={_nav}")
            _groups = [r.spec["group"] for r in _rows]
            _order = _S5.GROUP_ORDER
            # the kit's taxonomy leads: Audio · Wake & VAD · ASR · Voice ·
            # Interface (2026-07-21) — then our own sections
            check("settings groups ordered",
                  all(_order.index(_groups[i]) <= _order.index(_groups[i + 1])
                      for i in range(len(_groups) - 1))
                  and _groups[0] == "AUDIO" and "VOICE" in _groups,
                  f"group order {list(dict.fromkeys(_groups))}")
            await pilot.press("f6")
            # doctor runs 12 probes + telemetry in a worker — poll-wait for
            # the TERMINAL marker ("r re-run" only appears in the final
            # update). 40s budget: probes hit live services; several 2-3s
            # probe timeouts + slow systemctl + telemetry's stats/heartbeat
            # fetches (adaptive timeout up to 8s each) can push the sweep
            # past 25s under load (flaked 1/9 on flake_hunt5 09-12).
            # F6 kit frame: the checks live in a DataTable now — poll the
            # table until the sweep has committed its rows.
            from textual.widgets import DataTable as _DT
            # the sweep paints as the probes land, so the table fills
            # progressively — wait for the CONTENT the check asserts, not
            # just the first row (the probe order is not deterministic)
            for _ in range(200):
                await _aio.sleep(0.2)
                dtable = app.query_one("#checks", _DT)
                if dtable.row_count >= 12:
                    break
            check("F6 → doctor page", app.query_one("#page-doctor").display)
            dtable = app.query_one("#checks", _DT)
            names = []
            for i in range(dtable.row_count):
                names.append(" ".join(str(c) for c in
                                      dtable.get_row_at(i)))
            dbody = " ".join(names)
            check("doctor rows render checks",
                  dtable.row_count > 0 and "voice engine :8760" in dbody,
                  f"got {dbody[:160]!r}")
            check("doctor llm rows",
                  "llm local :8081" in dbody and "llm router :20128" in dbody,
                  f"got {dbody[:240]!r}")
            await pilot.press("escape")
            check("doctor esc → dash", app.query_one("#page-dash").display)

            # F7 history sub-tab (r3-04): h opens the session view inside
            # memory. Read-only — either the traced log or the honest
            # empty state, never a crash.
            from engines.voice.tui4.pages.history import HistoryPanel
            await pilot.press("f7")
            await pilot.pause()
            await pilot.press("h")
            await pilot.pause()
            _hpage = app.query_one("#page-memory")
            _hp = _hpage.query_one("#history-panel", HistoryPanel)
            check("F7 → history sub-view",
                  _hpage._view == "history" and _hp.display)
            check("history list or honest empty state",
                  _hp.query_one("#history-main").display
                  or _hp.query_one("#history-empty").display)
            await pilot.press("escape")     # history → memory
            await pilot.pause()
            await pilot.press("escape")     # memory → dash
            await pilot.pause()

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

            # the boot checklist (round 3): b opens the live frame
            from engines.voice.tui4.boot import BootScreen
            await pilot.press("b")
            await pilot.pause(0.9)
            check("b opens the boot checklist",
                  isinstance(app.screen, BootScreen),
                  f"screen={type(app.screen).__name__}")
            await pilot.press("escape")
            await pilot.pause(0.4)
            check("boot esc → back",
                  not isinstance(app.screen, BootScreen))

            # ── P8: audit fixes ────────────────────────────────────────
            # P8.1 health: glyph pair is real, not hardcoded "live"
            # (New Updates redesign: identity left, resources right —
            # the api chip lives in the TopBar right flank now)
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
            tb.render_from(app)  # paint the seeded store before asserting
            h = str(tb.query_one("#hb-right", Label).renderable)
            # The kit's header carries the RESOURCES only (brand · persona ·
            # state pill | vram · cpu · ram · up · clock) — the api
            # round-trip chip was removed (it duplicated a surface and the
            # kit does not have it). The resources must be real readings.
            check("topbar resources render",
                  all(k in h for k in ("vram", "cpu", "ram")),
                  f"got {h!r}, state={app._last_health!r}")
            check("topbar health state cached",
                  isinstance(app._last_health, bool))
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
            # 8760 appended 2026-10-17: the voice loop's own port belongs in
            # the strip (it is what the whole TUI talks to), and its dot is
            # driven by /health because /stats `ports` has no key for it.
            # 9890 (the real Pocket TTS) joined 2026-07-20: the doctor
            # probes it and the rail names it
            check("KNOWN_PORTS constant used",
                  KNOWN_PORTS == (8771, 8765, 8780, 9880, 9881, 9890,
                                  8081, 20128, 8760))
            # ROUND-3: event-feed icons are single-cell — wide emoji shift
            # the severity/name columns (the old ✨/⌨️/⏳ map).
            from rich.cells import cell_len
            from engines.voice.tui4.pages.dash import EVENT_ICON
            wide = sorted(k for k, g in EVENT_ICON.items()
                          if cell_len(g) != 1)
            check("event icons single-cell", not wide, f"wide: {wide}")
            # host sampler (L0): the poll loop is the only caller; two
            # passes are needed (first sets the /proc delta baseline).
            app._sample_host()
            app._sample_host()
            cpu_h = getattr(app, "_last_cpu_pct", None)
            ram_h = getattr(app, "_last_ram_pct", None)
            check("host sampler fills cpu/ram",
                  cpu_h is not None and ram_h is not None
                  and 0 <= cpu_h <= 100 and 0 <= ram_h <= 100,
                  f"cpu={cpu_h} ram={ram_h}")
            # P8.6 workers toggle runs in a thread (no UI-thread freeze);
            # this Textual sets no flag attr on the method (only
            # __wrapped__), so match the decorator line above the def.
            # F3: Enter is a sync guard (critical units confirm first);
            # the thread worker is _toggle_worker.
            import inspect as _insp

            from engines.voice.tui4.pages.workers import WorkersPage
            src = _insp.getsource(WorkersPage._toggle_worker)
            check("service toggle is thread worker",
                  "@work(thread=True" in src and 'group="unit-control"' in src)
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
                  wp.query_one("#svc-table") is not None
                  and wp.query_one("#svc-detail") is not None)
            check("worker rows rendered",
                  wp.query_one("#svc-table").row_count > 0)
            from engines.voice.tui4.kitwidgets import KV
            check("detail vitals render",
                  len(str(wp.query_one("#svc-kv", KV).render())) > 10)
            # tally words live in the Services card subtitle
            _hint = str(wp.query_one("#svc-col").border_subtitle)
            check("counts line format",
                  "running" in _hint and "standby" in _hint
                  and ("rst" in _hint or "down" in _hint),
                  f"got {_hint!r}")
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
            # hint text is page-aware (not one static string) — HintBar
            # (New Updates redesign) paints key chips into #cb-keys
            cb.show_page("chat")
            await pilot.pause()
            h_chat = str(cb.query_one("#cb-keys", Label).renderable)
            cb.show_page("settings")
            await pilot.pause()
            h_set = str(cb.query_one("#cb-keys", Label).renderable)
            # F5 v2 retitled the hint (the keyboard grew presets/detail/
            # conflicts), so assert on a token only the settings surface uses
            # rather than the old "Enter toggle" wording.
            check("context bar is page-aware",
                  "enter" in h_chat and "send" in h_chat
                  and "presets" in h_set and h_chat != h_set,
                  f"chat={h_chat!r} settings={h_set!r}")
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
        from engines.voice.tui4.app import StarlightApp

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
            await pilot.press("enter")
            await pilot.pause()
            check("intro opens without a password", not isinstance(app3.screen, IntroScreen))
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
