# Contributing to the Starlight Voice TUI (`tui4`)

**Starlight UI** is the supported terminal interface. Run `starlight ui`
or `starlight ui [dash|chat|workers|miclab|settings|doctor|memory|stt]`.
The implementation remains in `engines/voice/tui4`; legacy dashboards
are retired. The same command starts the five local runtime units.
The Monospace design standard and original design kit remain the visual reference.

## Opening sequence and voice view

Run `starlight ui` in Kitty for the animated eclipse and the Prism voice
view. Enter, Esc or a click skips the four-second opening. Use
`starlight ui --skip-intro` to go directly to the workspace. Press B on
the dashboard to inspect startup checks again.

F10 expands the voice view. Ctrl+S switches visualizers and Ctrl+G pauses
motion. The microphone trace uses captured input levels. Playback is
indicated by outgoing waves because the engine reports playback state.

The image renderer uses NumPy, Pillow and Kitty graphics. When graphics
are unavailable, the terminal draws the eclipse and voice traces using
Unicode cells. The startup artwork runs independently of the service
checks. Only measured voice loading steps can produce a progress percentage.

The [opening preview](starlight-intro.mp4), [dashboard](starlight-dashboard-preview.png),
[80×24 dashboard](starlight-compact-preview.png) and [voice view](starlight-voice-preview.png)
use sample telemetry.

## Themes and controls

Ctrl+T opens the [theme picker](starlight-themes-preview.png). Use the arrow
keys or click a swatch to preview it. Enter saves the choice for future
launches, including the opening sequence. Esc restores the previous theme.
Changing the theme leaves the active voice alone.

| Theme | Appearance |
| --- | --- |
| [Moonlight](starlight-moonlight.png) | Blue glass, a luminous crescent and gold highlights |
| [Zero Two](starlight-zero-two.png) | Paired crimson arcs, blush light and seafoam input meters |
| [Pitch Black](starlight-pitch-black.png) | Pure black surfaces, silver edges and grayscale graphics |

The [motion preview](starlight-themes.mp4) shows the three themes in Kitty
with sample activity and test tones. [Starlight Dawn](starlight-dawn-preview.png)
remains available for daylight use.

The picker has 12 themes. Starlight and Tokyo Night resolve to the default
Starlight Night, Zero Signal resolves to Zero Two, and Graphite resolves
to Pitch Black. The saved name lives beside the setup marker in
`$XDG_STATE_HOME/starlight/tui/theme` or `~/.local/state/starlight/tui/theme`.
Frozen UI tests skip preference reads and writes.

On Dashboard and Chat, press / to type, Enter to send, and Esc to keep a draft. If a send fails while you are writing a new message, clear the field and use Ctrl+R to recover the failed message. Click a footer shortcut to run it. Ctrl+H opens the scrollable shortcut reference.

## Output spectrum

On the dashboard, press V or enter `/viz` to replace the timing tiles with
the [output spectrum](starlight-spectrum.png). V restores the tiles.
The orb keeps its size in the [compact layout](starlight-spectrum-compact.png)
and F10 voice view. Shift+V or a click switches between bars and
[frequency history](starlight-spectrum-history.png). New samples appear at
the bottom. Ctrl+G pauses motion.

CAVA monitors system playback across 64 bands from 50 Hz to 8 kHz.
The microphone has its own meter. The bars use a square-root height scale
and briefly hold falling peaks. Silence settles to zero. If the source
disconnects, click the panel to retry. Hiding the spectrum or leaving
the dashboard stops the monitor. Returning to the dashboard restarts it
if V was enabled.

The [motion preview](starlight-spectrum.mp4) uses sample engine activity
and CAVA measurements of generated test tones. The recording is silent.

Kitty receives one image placement per geometry. Subsequent frames update the existing root frame in place. Keep the previous image visible during chunked transfers and ensure the first frame after a theme switch matches the background. The renderer and palette checks live in `test_theme_frames.py`.

## Architecture map

```
engines/voice/tui4/
├── app.py           StarlightApp — topbar, page switching, bindings, help
│                    overlay; action_command_palette override (ctrl+p)
├── fx.py            Intro layout, service grid and animation lifecycle
├── horizon.py       Procedural eclipse, starfield and title animation
├── lightfield.py    Kitty graphics transport and character-cell rendering
├── prism.py         Voice shader and orbital markings
├── spectrum.py      Output bars, peak decay and scrolling frequency history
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
