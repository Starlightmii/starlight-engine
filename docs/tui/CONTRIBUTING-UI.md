# Contributing to the Starlight Voice TUI (`tui4`)

The default terminal UI is **tui4** — a Textual rewrite of the v1 dashboard,
built to the Monospace TUI Design Standard
(`docs/tui/monospace-tui-design-standard.md`). v1 (`voice_tui.py`) remains
as a fallback; the flip lives in `engines/voice/realtime_voice.py` (`ui`
branch). Launch surfaces: `starlight ui [dash|chat|workers|miclab|settings|
doctor]` (top-level), `starlight voice ui`, and `starlight voice` (no args
→ interactive voice menu).

## Architecture map

```
engines/voice/tui4/
├── app.py           StarlightApp — topbar, page switching, bindings, help
│                    overlay; action_command_palette override (ctrl+p)
├── engine.py        EngineClient — ONLY door to the voice engine (:8760).
│                    Pages never call HTTP directly
├── theme.py         STATUS_GLYPH pairs (§R3.4 color+symbol), palette refs
├── fuzzy.py         Palette fuzzy rank: prefix > word-boundary > run >
│                    subsequence; ties by compactness (Mono §11.5 recipe)
├── palette.py       Ctrl+P command palette (modal). NAV entries switch
│                    pages; registry entries dispatch via pages/settings.run
│                    in an app worker thread, ack in topbar #tb-stage
├── smoke_test.py    21-check pilot test (pages, help, settings, doctor,
│                    palette, fuzzy unit)
├── polish_test.py   P6 audit: §1.5/§1.6 resize sweep, §10.1 fade,
│                    SVG snapshots → snapshots/
├── snapshots/       Reviewable per-page SVGs (regenerate via polish_test)
├── pages/
│   ├── dash.py      Dashboard: persona, pipeline stage, mic/wake meters
│   ├── chat.py      Conversation feed (F2/2)
│   ├── workers.py   systemd service rows, r refresh, s toggle voice loop
│   ├── miclab.py    Mic Lab over the engine API (F4/4; pty test miclab_pty_test.py)
│   ├── settings.py  F5/5 — live config registry (single source of truth
│   │                for both the page AND the palette), enter toggle,
│   │                tab cycle, r reload; 2s TTL cache for palette use
│   └── doctor.py    F6/6 — 9 real probes, progressive render (§10.2)
└── ...
```

**One registry, two surfaces.** `pages/settings.actions()` is the single
source of truth: it reads live config (`GET /config`, systemctl states) and
returns `(section, label, value, kind, key)` rows. The F5 screen renders it;
the palette filters it. Mutations go through `pages/settings.run(key)`,
which POSTs to the engine and returns an ack line shown in the topbar.

## Theming (.tcss / CSS)

Colors come from `theme.py` (semantic + symbols, never color alone — §R3.4).
Page CSS lives inline in each page class (`CSS = """..."""`). Use Textual
`$accent`, `$surface`, `$border` vars; animates are §10.1 tiers only
(instant / 50–100ms / 150–300ms / 300–500ms; never >500ms). Example: the
page-switch fade in `app.py` (`styles.animate("opacity", 1.0, duration=0.18)`).

## Adding a page

1. Create `pages/<name>.py` with a `Static`-based widget, `can_focus = True`.
2. Register in `app.py`: import, `yield` it in `compose`, add to the
   `ids` map in `action_page`, add `Binding("fN,N", ...)` — **both** the
   F-key and the number (Mono §2.2: F-keys MUST have a common-key
   equivalent), and a help row in `HelpOverlay`.
3. If it belongs in the palette, add a NAV entry in `palette.py` or a
   registry row in `pages/settings.actions()`.
4. Extend `smoke_test.py` (page switch + render) and, if visual,
   regenerate snapshots with `polish_test.py`.

## Tests

```bash
# 21-check smoke (boots the app headless via pilot)
python -c "import sys; sys.path.insert(0,'.'); \
  from engines.voice.tui4.smoke_test import main; raise SystemExit(main())"

# P6 polish audit (resize, fade, snapshots)
python -c "import sys; sys.path.insert(0,'.'); \
  from engines.voice.tui4.polish_test import main; raise SystemExit(main())"

# engine must stay untouched
python engines/voice/moon/miclab_selftest.py   # 30/30

# browser mode (contributor screenshots)
textual serve 'engines.voice.tui4.app:StarlightApp'
```

## Gotchas (learned the hard way)

- **Modal screens hide the topbar DOM.** App-level timers that
  `query_one("#tb-clock")` MUST guard with try/except — under the palette
  the label isn't mounted, and the crash eats subsequent keypresses.
- **`App.run_action` is a coroutine** in Textual 0.89. Never
  fire-and-forget it from `on_key`; call `app.action_page(...)` directly.
- **Focus order matters.** Focus the incoming page BEFORE hiding the old
  one — a `display:none` widget holding focus crashes the 0.89 renderer.
- **Workers must not raise.** `EngineOffline` inside a `@work(thread=True)`
  worker marks the app failed; guard engine calls inside the worker body.
- **`app.call_from_thread`, not `self.call_from_thread`** — the method
  lives on the App.
- **Don't animate `page.opacity`** (read-only composite); animate
  `page.styles.opacity` (`styles.animate` has no `initial_value` kwarg —
  set the start value first).

## Mono-standard checklist for every PR

- [ ] Every interactive element keyboard-reachable (§2.1)
- [ ] F-key + common key both bound (§2.2)
- [ ] `?` help updated with the new keys
- [ ] Status = glyph pair (§R3.4); disabled = dim, never hidden (§8.3)
- [ ] No transition >500ms (§10.1); >100ms ops show feedback (§10.2)
- [ ] Renders at 80×24 and after live resize (§1.5/§1.6)
- [ ] `smoke_test.py` + `polish_test.py` pass; miclab_selftest 30/30
