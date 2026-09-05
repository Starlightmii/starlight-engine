# Plan: Starlight Dashboard + Help Rebuild — aesthetic, all parameters

**Date:** 2026-09-04 · **Repo:** `~/Projects/starlight` · **Venv:** `/opt/starlight-venvs/moonlight-v2/bin/python`
**Read first:** `engines/voice/tui4/RESEARCH.md` (the patterns this plan applies — 0.89-source-verified), `docs/tui/CONTRIBUTING-UI.md`.

## Goal
Two surfaces, one visual language:

1. **`starlight` with NO args** → launches the tui4 Dashboard (today it dumps usage text). This is the new front door.
2. **`starlight --help`** → rebuilt: complete parameter reference (every command, flag, service, port), colorized, aligned, never stale.
3. **The Dashboard itself** gets the RESEARCH.md Top-5 quick wins applied + rebrand to plain **STARLIGHT** + one dense "all parameters" status strip (GPU, VRAM, LLM mode, all six ports, persona, uptime).

## Current context (verified 2026-09-04)
- tui4 lives in `engines/voice/tui4/` — `app.py`, `theme.py`, `theme.tcss`, `pages/{dash,chat,workers,miclab,settings,doctor}.py`, `engine.py` (EngineClient → :8760 `/health` `/stats` `/mic` `/events` `/chat`). Textual **0.89.1** pinned. Default entry already: `starlight voice ui` → `cli/switchboard.py` `elif cmd == "ui":` → `engines.voice.realtime_voice.handle_cli("ui")`.
- `cli/switchboard.py::show_usage()` (~116 lines, one f-string) renders the current help. `main()` treats "no args / --help / -h / help" identically.
- **Verified nothing depends on bare `starlight` printing usage** (checked user_scripts/, pi extension, skills — no wrapper calls it without args).
- Dash internals: pipeline chips are ONE `Static#pipe-row` rendered from markup strings (`_chip()` at `pages/dash.py` ~line 8190 region); RMS history is a `deque` drawn as block chars `▁▂▃`; event feed is `EventFeed(Static)` text lines, newest-first.
- Top bar: `APP_TITLE = "STARLIGHT"` already correct in `app.py`; `🌙` + "VOICE" suffix in `#tb-title`; tabs `◆ dash ◇ chat` built in `_tick()` from `PAGES` tuple.
- Suites: `tui4/smoke_test.py` (21 checks) + `tui4/live_check.py` (8 checks; needs `systemctl --user start starlight-voice-loop` first, then curl :8760/health).
- RESEARCH.md Top-5: ① TCSS transitions on chips/meters ② EventFeed→RichLog ③ Sparkline ④ real `Theme` object ⑤ snapshot tests.

## Taste guardrails — NON-NEGOTIABLE (the implementer is assumed to have bad taste)
- **NO sci-fi.** No bracket decoration `[<>]`, no glyph spam, no neon glow, no Orbitron vibes. 
- Modern-minimal **but DENSE**: every panel shows real data, never blank filler. "Empty/ugly" → add live parameters, not whitespace.
- **Every state change animated** (180–320 ms, `out_cubic`). Static UI = failure.
- Status is **always color + symbol** (§R3.4): `theme.STATUS_GLYPH`, never color alone.
- v1 palette from `theme.py` is the ONLY palette. No new hexes in Python; colors live in `theme.tcss` by id/class.
- Never swallow ESC; disabled = dim; case-insensitive commands; don't remove features; don't touch pages other than listed; keep the `#tb-clock` modal guard, focus-new-page-before-hiding-old, guard `EngineOffline` in `@work`, never call `App.run_action` sync (it's a coroutine), animate styles.opacity only via `.animate()`.

## Proposed approach — 6 phases, each independently shippable

### Phase 0 — Orientation (read-only, 10 min)
Run both suites to confirm green baseline: `smoke_test.py` (21/21) and `live_check.py` (8/8, engine up). Read `RESEARCH.md` sections referenced below (§1.3, §2.4, §2.5, §3.1, §4.2).

### Phase 1 — Theme foundation: register a real `Theme` (RESEARCH §3.1)
**Files:** `engines/voice/tui4/theme.py`, `app.py`, `theme.tcss`
- In `theme.py`: `from textual.theme import Theme` + build `STARLIGHT_THEME = Theme(name="starlight", primary=MOONLIGHT, secondary=ZERO_TWO, accent=ACCENT, warning=WAITING, error=FAILED, success=HEALTHY, background=BG, surface="#26233A", dark=True)`.
- In `app.py` `on_mount` (before anything else): `self.register_theme(STARLIGHT_THEME)`; `self.theme = "starlight"`.
- Then replace literal `$accent`-only styling in `theme.tcss` with semantic roles (`$primary` for brand purple, `$accent` cyan stays for selection). Palette stays single-source in `theme.py`.
- Rebrand: `#tb-title` label → `STARLIGHT` only (drop the `🌙 … VOICE` suffix; the moon emoji may stay as the single brand mark). `LoginScreen` `#login-title` and screen subtitle `TITLE` updated to match ("STARLIGHT · access", "STARLIGHT · tui4").

### Phase 2 — Composition: chips become real widgets (RESEARCH §1.3 prerequisite)
The critical unblock: **TCSS transitions cannot animate markup inside one big `Static` string.** Refactor first or Phase 3 does nothing.
**Files:** `pages/dash.py`, `theme.tcss`
- New `PipeChip(Static)` widget class: `set_active(bool)` toggles CSS class `active` (vs `dead`). Content per chip: `● LABEL` (glyph pair).
- `#pipe-row` becomes `Horizontal` of 7 `PipeChip`s (MIC, WAKE, VERIFY, ASR, LLM <MODE>, TTS, SPEAK) + the persona `Static`. LLM label still updates text per mode.
- Move state-driven color OUT of Python markup: `.active { color: $primary; } .dead { color: $text-disabled; }` in `theme.tcss` (glyph `●`/`○` swapped by class via two Spans or CSS `content` — simplest: Python swaps the glyph char only, CSS owns color).
- Same treatment for the four wake bars: keep `theme.bar()` text (it's fine) but wrap each in a `Static` child so class toggles drive color, not Python hexes.

### Phase 3 — Motion layer (RESEARCH §1.3)
**Files:** `theme.tcss`, `pages/dash.py`, `app.py`
- TCSS (verified-animatable properties only: `background`, `color`, `opacity`, `offset` — NOT width/height):
  ```tcss
  PipeChip { transition: color 200ms out_cubic, background 200ms out_cubic; }
  #pipe-row PipeChip.-active { color: $primary; }
  #pipe-row PipeChip.-dead   { color: $text-disabled; }
  MeterRow  { transition: color 240ms out_cubic; }
  #pages > * { transition: opacity 240ms out_cubic; }
  ```
- Page switch animation in `app.py` page-switch action: after focusing the new page (BEFORE hiding old — existing gotcha), `self.animate("styles.opacity", 1.0, from_=0.4, duration=0.18)` on the incoming page container. Keep it subtle.
- Ring `◔◑◒◓` and listening-state text keep their current tick logic — they're already animated.
- Each `PipeChip` gets a one-shot `self.styles.offset` nudge (`animate` 120 ms) on `set_active` transitions to False→True, so activations "pop" without layout shift.

### Phase 4 — Data density: EventFeed→RichLog, Sparkline, sysrow (RESEARCH §2.4, §2.5)
**Files:** `pages/dash.py`, `engine.py` (read-only additions if fields missing)
- **EventFeed → `RichLog`**: `RichLog(markup=True, highlight=False, wrap=False, scroll_end=True)`. Write chronological (oldest→newest, `scroll_end` keeps tail visible) — this intentionally replaces "newest-first" with true scrollback. Keep `EVENT_ICON` map; per-line `Text` with dim timestamp + colored event class. Dedupe by event id (track last-seen).
- **Sparkline**: replace hand-drawn `▁▂▃` RMS wave with `textual.widgets.Sparkline`: `Sparkline(self._rms_hist, summary_color=theme.ACCENT)`; each poll, set `.data = list(self._rms_hist)`. Color bands come from the widget (min/avg/max summary) — delete the `blocks` string.
- **sysrow strip** (the "all parameters" ask) — one new `Static#sysrow` under the pipe row, updated each 2 s poll:
  ```
  ◉ :8771 engine  ◉ :8765 asr  ◉ :9880 tts  ◉ :9881 kokoro  ◉ :8081 llm  ◉ :20128 omni
  GPU 42% 3.1/6.0GB · LLM both · TTS idle · persona moonlight · up 3h12m
  ```
  - Port dots from `ENGINE.health` + per-port `EngineClient._get("/health")` probes (add a `probe_ports()` to `engine.py` returning `{port: bool}`; each probe 0.5 s timeout, run inside the existing 2 s poll, not the 0.5 s one).
  - GPU/VRAM: read `/stats` for existing fields; if `gpu_util`/`vram_used_gb` are absent, extend the voice-loop `/stats` payload (single dict entry) — do NOT shell out from the UI process.
  - Offline port → `○` + dim (glyph pair rule).

### Phase 5 — CLI: `starlight` front door + rebuilt help
**Files:** `cli/switchboard.py` (only `show_usage()` + `main()` prologue)
- `main()`: when no args → run the `ui` branch (launch dashboard). `--help/-h/help` keep printing usage. Implementation: in the no-args case, `sys.argv = [sys.argv[0], "ui"]` and fall through (mirrors the existing `switchboard` argv re-slice).
- Rewrite `show_usage()` using `rich.console.Console` + `rich.table.Table` (rich ships with textual in the venv — no new dep). Rules:
  - Same 6 sections, same command list — audit it: EVERY command line must show its parameters (e.g. `logs <svc> [-f] [N]`, `test tts <voice> "<text>"`, `voice mode <local|both|omni>`, `chat [--zero] [--mute] <msg>`, `off [--all]`, `cockpit [persona] [classic]`). If a command takes it, the help shows it — no exceptions.
  - Keep the dynamic `← current` LLM-mode marker (`_mark`), the SERVICES block, and the PORT MAP block verbatim in content.
  - Column-aligned (`Table(box=None, pad_edge=False)`), section headers in `$accent`-cyan ANSI, dim descriptions, moon emoji only in the banner line. 80 cols max.
  - Add a first line: `Usage: starlight            launch the live dashboard` — the no-arg behavior is now real and must be documented.

### Phase 6 — Tests + verification
**Files:** `tui4/smoke_test.py`, `tui4/live_check.py`
- Smoke additions (+6 → 27 checks): PipeChip class exists & toggles `-active`/`-dead`; `#pipe-row` contains 7 PipeChips; EventFeed is a `RichLog`; Sparkline present on dash; `#sysrow` exists; `App.THEMES`/registered theme name == `"starlight"`.
- `live_check.py` unchanged in spirit (8 checks) — all must still pass.
- Switchboard: `python cli/switchboard.py --help` renders without ANSI when piped (rich auto-detects — verify with `| cat`); `starlight` with no args boots the dashboard and Ctrl+C exits clean.
- Optional P2 (skip if time-boxed): pytest-textual-snapshot layer per RESEARCH §4.2 (needs `pip install pytest-textual-snapshot` into moonlight-v2 — ask before installing).

## Step-by-step (ordered, commit after each green suite run)
1. Phase 1 theme object + rebrand → smoke 21/21.
2. Phase 2 chip/pipe refactor (no motion yet) → smoke + live_check green.
3. Phase 3 transitions + page-fade → smoke green, manual visual check on both pages.
4. Phase 4 RichLog + Sparkline + sysrow (+ any `/stats` field additions) → all suites green, engine restarted.
5. Phase 5 switchboard help + no-arg default → `--help` eyeball, no-arg launch, `starlight voice ui` unchanged.
6. Phase 6 new smoke checks → 27/27 + live 8/8. Commit series, push `starlight <branch>:main` per convention.

## Files likely to change
| File | Change |
|---|---|
| `engines/voice/tui4/theme.py` | +`STARLIGHT_THEME`, no other palette edits |
| `engines/voice/tui4/app.py` | register/apply theme, page-fade animate, title labels |
| `engines/voice/tui4/theme.tcss` | transitions, chip/meter/sysrow rules, semantic roles |
| `engines/voice/tui4/pages/dash.py` | PipeChip composition, RichLog feed, Sparkline, sysrow |
| `engines/voice/tui4/engine.py` | +`probe_ports()`, optional `/stats` passthrough |
| `cli/switchboard.py` | `show_usage()` rewrite, no-arg → ui |
| `tui4/smoke_test.py` | +6 checks |
| voice-loop `/stats` source (find via `grep -rn "def stats" engines/voice`) | +gpu/vram fields if missing |

**Not touching:** other pages' logic, `realtime_voice` pipeline behavior, services, `RESEARCH.md`.

## Risks / tradeoffs
- **Chips refactor** is the riskiest step (biggest diff, smoke asserts may reference old markup) — that's why it's its own phase with suites between.
- RichLog changes feed reading order (newest-first → scrollback). Accepted tradeoff; call it out in the commit message.
- TCSS transitions silently no-op on non-animatable props (width/height/text-style) — restrict to the four listed.
- No-arg behavior change: verified nothing depends on bare `starlight`; if the user objects, revert is one line in `main()`.
- Port probing adds 6 × ≤0.5 s every 2 s — keep in the 2 s poll, never the 0.5 s one; probe with short timeout and cache last state.

## Open questions
None blocking. Decisions taken: no-arg = dashboard; help keeps emoji only in banner; feed becomes chronological scrollback; snapshot tests deferred as optional P2.
