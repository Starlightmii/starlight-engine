# TUI Issue Log

Running notes for bugs/frictions found while working on the TUI. Append, don't reformat.
Fixed items move to the bottom section with the commit hash.

Status: `open` | `known` (real, not fixing now) | `not-a-bug` (investigated, no change needed) | `fixed`

---

## Open

| # | Where | Symptom | Cause (if known) | Sev | Status |
|---|-------|---------|------------------|-----|--------|
| 4 | tui4 golden gate | Pristine `master` FAILS `test_page_golden` for dash, workers and settings while chat/miclab/doctor/memory/stt pass. The documented CI gate is already red, so a real regression can hide behind "it was already failing". | Goldens stale vs. current default state; nobody re-ran `--snapshot-update`. Verified by stashing ALL tui4 changes and re-running per-page. | med | open |
| 5 | `test_snapshots.py` docstring | Says `cd engines/voice/tui4` then `python -m pytest test_snapshots.py`, but that cwd fails `ModuleNotFoundError: No module named 'engines'`. Only works from repo root. | Stale docstring wording. | low | open |
| 6 | tui4 core `alert` state | `SPECS["alert"]` (chaos jitter + double ripples) is unreachable — `feed()` is only ever called with `idle`, `offline`, and the 7 pipeline states. Dead motion spec. | No caller maps an error/interrupt event to `core.feed("alert")`. | low | open |
| 7 | engines/voice -> cli | Layering violation: engine code imports from the CLI package (1 edge against the dominant `cli -> engines/voice` direction, 9 edges). `(root) <-> cli <-> engines/voice` cycle, 14 edges. | Voice TUI reaches back into CLI helpers instead of `core/` | low | open |
| 8 | voice_tui.py (75KB) vs tui4 (3.3KB pkg) | Five TUI generations in-tree (`voice_tui.py`, `voice_tui_v2.py`, `jarvis_tui.py`, `tui3/`, `tui4/` + `staros/panels.py`). Only tui4 launches by default; the rest are fallbacks or museum code. | Accretion, nothing ever deleted | med | open |
| 9 | tui4 `/stats` gaps | No `audio_level` and no emotion 6-axis over HTTP. `audio_level` exists in-process only (`engines/core/engine.py:396`, 20Hz, internal bus) — holo-deck gets it via SSE. Any waveform-ring / 6-axis work needs a new `GET /level` + `GET /emotion`. | Holo-deck H4 emits to SSE, never exposed as a plain GET. | low | open |
| 17 | `engines/voice/main.py:1595` | `/perf` turns carry `"ts": ev.get("ts", 0)` but the engine's `log_event` writes the key `timestamp`, not `ts` (verified: `_tui4_cache` uses `ts`, ring events use `timestamp`). So every turn in `/perf` has `ts: 0` — turn ordering/age in the rail is unavailable and a time-axis sparkline is impossible. | Key mismatch, `ts` vs `timestamp`. Frontend cannot fix; needs an engine-side one-word change. | low | open |
| 18 | `voice_loop._compute_stage_ms` | `tts_say_0` / `tts_done_0` are **never recorded** by `_timeline()` anywhere in `voice_loop.py` (grep: only referenced in `_compute_stage_ms` itself and its docstring). Therefore `tts_first_sentence_ms` and `first_audio_out_ms` can never be populated — the 🔊/audio fields of the F2 badge strip are permanently empty on every turn, voice or text. | The timeline events the metric derives from were never wired up. | med | open |
| 19 | F2 text-input turns | `engines/voice/main.py:2145` emits `VoiceLoopComplete` from the `/chat` text path with **no preceding `ReplyText`** (that event only comes from `voice_loop.py:2313/2342`). F2's metrics branch was gated on `_pending_reply`, which only ReplyText sets — so typed turns never printed any per-turn timing. Fixed in F2 (see #5); engine side is fine as-is. | Implicit contract between two emitters that was never true for the text path. | med | fixed |

## Known / accepted

| # | Where | Note | Sev |
|---|-------|------|-----|
| 10 | tui4 dash panels | Any bracket color tag inside a multi-line f-string concat must itself be `f"..."` — one missing prefix raises MarkupError and kills the whole page. Guarded by `smoke_test.py`, still a live footgun for every new panel. | med |
| 11 | lens/pyright on tui4 | (a) Sibling-package relative imports (`tui3` from `tui4`) don't resolve; (b) `soundfile`/`sounddevice` report missing; (c) 43 findings in `app.py` (resume/halt/transform/_t0/action_quit/`is True`/`query_one(f"#...")`) — ALL proven pre-existing by stash-probe, and (d) ast-grep flags `query_one(f"#{...}")` as a SQL-INJECTION sink because of the method name. | - |

## Investigated — NOT bugs (do not "fix" these)

| # | Reported as | Reality |
|---|-------------|---------|
| 12 | "Hero is an off-center flat dot-blob, no ring/ripples/waveform" | Sphere was **already horizontally centered**; it was squashed into 6 of 24 rows by a double `/4` (see #1). Orbit moons, sonar ripples, edge shading and the speaking pulse all already existed in `core.py` — merely invisible. |
| 13 | "Second stray redundant input box mid-left" | It's `#event-feed`, an empty 4-row `RichLog` (0 events at the time), not an input. tui4 has exactly 3 `Input`s: login, chat, dash. |
| 14 | "Top pips and bottom strip disagree about asr" | They agree. Top-left `eng` was the engine core `:8760` (UP); bottom `:8771` is the **orchestrator** (genuinely down). Two different services sharing the word "eng" — fixed by renaming the top one (#3). |
| 15 | "No right PERFORMANCE/telemetry column, just void" | The column existed with COGNITIVE/HARDWARE/BIOMETRIC/sparkline/spectrum all present — every child was laid out **outside** the container's clip edge (see #2). |
| 20 | F2 "blurry pink background" | Not our code. tui4 declares `background: transparent` on `#chat-log` and every panel color is opaque — the pink is the **kitty matugen theme** (`~/.config/kitty/kitty-colors.conf`: `background #1e1010`, included from `kitty.conf:6`), showing through. Changing tui4 CSS cannot fix it; the terminal must stop being transparent. | Terminal-level, not TUI-level. |
| 21 | F2 "enormous unused void" / "3-column but code is 2-column" | Only the RIGHT void was real (fixed: `#chat-rail`). The transcript pane was already `1fr`; the apparent emptiness was an empty event log plus the rail not existing. | - : the "stray pink" and "half the screen" diagnoses were half right. |
| 22 | F2 "no streaming / thinking visual" | Already exists: `#chat-turn` renders `✧ thinking... T+N.Ns` → `♪ speaking...` → `◉ hearing you`, re-derived from engine truth every 500ms poll (`_turn_refresh`). The screenshot caught it in its resting `○ listening` state. Live ⚡-during-streaming is NOT possible without engine token events (`ReplyText` has no token payload, and the text path emits no `ReplyText`). | - |
| 23 | F2 "core DOWN" in the screenshot | The engine was UP the whole time I worked (`/health` → 200, uptime 1h41m). The ✕ was a transient at screenshot time, or the health probe's 2s cache. | - |
| 24 | F2 "reply not in-character" | Cannot be fixed in the TUI: the reply text is the engine's LLM output. F2 can only LABEL which brain produced it (done: `src OMNI` from `stats.llm_mode`) — rewording is an engine/prompt concern. | - |
| 26 | `engines/voice/voice_loop.py:2313` | **`[voice: name]` control tag leaks into the transcript.** `split_worker_lines` (voice_loop.py:1425) strips the tag for TTS — its own docstring says "stripped and never spoken aloud" — but `ReplyText` (L2313) logs the **raw** LLM output, so the directive renders in every transcript (live repro: reply came back as `[voice: Qiqi] telemetry`). Fixed at F2's render choke point (`_clean_reply`, leading-only per line, same shape as `_WORKER_TAG_RE`; mid-line brackets are user text). Engine-side root fix: log the already-split body instead of raw `response`. | Engine logs text it already knows is dirty. | low | open |
| 27 | intent router, live | "what is the weather like?" → reply `In like?: Clear , +29°C…` — the router split on "what is the" and passed `In like?:` through as the reply prefix. Harmless here, but it mangles the sentence on every weather query. | Engine-side (intent router), out of TUI scope. | low | open |

## Fixed

| # | Where | Fix | Commit |
|---|-------|-----|--------|
| 1 | `tui4/core.py` `_frame` + `render_line` | Sphere squashed to 6 of 24 rows: `rows = size.height // 4` divided twice (rows are CELL rows but `put()` already does `gy>>2`). Now `rows = size.height`; guard/cell-lookup drop the extra `/4`. Hero went 18x9 cells -> full 73x24. | (6af505f) |
| 2 | `tui4/theme.tcss` | Whole right telemetry column rendered blank: `#listen-panel` had no height rule so it claimed all 25 rows, pushing `.pn`/`#vad-gate-row`/`#rms-caption`/`#spectrum-row` past the clip edge. Added `#listen-panel { height: 1 }`. | (6af505f) |
| 3 | `tui4/app.py` TopBar | `eng` label renamed to `core` — it reads engine `:8760` (`ENGINE.BASE`), not the `:8771` orchestrator the sysrow dot shows. | (6af505f) |
| 5 | `tui4/pages/chat.py` P0 | **Per-turn timing never rendered on typed turns.** The `VoiceLoopComplete` branch required `_pending_reply` (only set by `ReplyText`, which the text path never emits) → fell through to the generic line and dropped `stage_ms`. Now renders the reply when needed and always prints the badge strip. Badges: `⚡ ttft` · `w/s` · `🔊 tts` · `audio` · `⏱ total` · `src <mode>`. `w/s` is honestly a words/s proxy — no token counts exist. | (6af505f) |
| 6 | `tui4/pages/chat.py` P2 | **Transcript was half syslog.** `ASRSwapRestart`/`SysmonAlert`/`ASRRecovered`/`ConfigChanged` interleaved with conversation. Now collapsed to one dim tally line (`⚙ ConfigChanged ×47 · …`), with `E` dumping the raw tail on demand. Caught a follow-on bug: a 100%-noise ring (measured 50/50) left the pane blank because every event `continue`d — tally now flushes at end-of-pass. | (6af505f) |
| 7 | `tui4/pages/chat.py` P1 | **Right void filled** with a TURN TELEMETRY rail from `GET /perf` (the only endpoint with `stage_ms` + avg/best/worst; `/stats` has no timings, `/resources` is 404) + 2 Sparklines (latency, ttft) over the last 10 turns. Text-cached so a 2 Hz poll against a static rail is one string compare. Hidden under `.narrow`. | (6af505f) |
| 8 | `tui4/engine.py` | Added `perf()` client method. | (6af505f) |

Bonus cleanups while in F2: reused `dash._f` instead of a second `float()` reader; replaced the raw `urllib` `/config` probe with the shared JSON reader; `zip(..., strict=True)`; fixed an `int()`-on-JSON in my own sparkline code. Remaining lens findings in `chat.py`/`engine.py`/`app.py` → stash-proved pre-existing (#11).

Bonus cleanups in `core.py`: hoisted the doubly-imported `Strip` to module level (removed 2 function-local imports), and guarded the `hexes.get(slot)` `int | None` lookup. Both were pre-existing lens findings (#11c) that were cheap to actually fix.
| 28 | `tui4/pages/workers.py` P0/P1 | **F3 rebuild: flat 10-row list → grouped list + detail pane.** 45% list | 55% detail (status · since/uptime · PID · RSS+VRAM · restarts · last exit · placement tag · live journal tail `-n 15` · RSS sparkline). Groups LOOP/ENGINE/TTS/ASR/LLM/ROUTER/POCKET with `▌` headers; CPU twins + pocket adapter indented `↳`. Dependency cascade: voice loop / pocket adapter dim with "↳ blocked by engine core · pocket TTS" when the dep is down (unknown dep state ≠ blocked — no alarm during probing). | (fb32c89) |
| 29 | `tui4/pages/workers.py` P2 | **"(disabled at boot)" was a stale string in the desc** — voice loop is actually enabled. Now probes `systemctl is-enabled` per unit; active-but-disabled renders amber `▲ running · not-enabled-at-boot`. | (fb32c89) |
| 30 | `tui4/pages/workers.py` P2/P5 | **Footer counts lied.** `unknown`/unprobed rows were dropped (10 rows → "4 running · 2 standby · 1 down"; sum never matched). Every non-running/standby state now counts toward `down`; keys live ONLY in the ContextBar (P5 de-dup). | (fb32c89) |
| 31 | `tui4/pages/workers.py` P3 | **Enter was one keystroke from `systemctl stop` on the engine.** Critical units (engine core, voice loop) now push a ConfirmScreen (y confirm · n/Esc abort); others still toggle instantly. Toggle worker renamed `_toggle_worker` (smoke source-check retargeted). New UI checks never answer "y" — the modal is always aborted, no live service is touched by tests. | (fb32c89) |
| 32 | `tui4/pages/workers.py` P6 | **Opaque void bg**: `Screen { background: #05070A; }` — every cell gets an explicit background so terminal transparency can't bleed through panels. All 8 goldens regenerated (bg is global). NOTE: if the pink bleed survives, it's kitty `background_opacity` fading even explicit cell colors (root of #20) — terminal-side one-liner, TUI side is done. | (fb32c89) |
| 33 | `tui4/pages/workers.py` P7/P8 | **"/" inline filter** (substring on name/unit/desc; group headers hide when their group empties; Esc clears, then falls back to dashboard) + **P placement twin**: ASR/LLM rows cycle GPU↔CPU through the Settings registry (`asr_device`/`llm_device`, the tested exclusive-swap path); non-twin rows flash "no placement twin". | (fb32c89) |
| 34 | `tui4/app.py` | **`action_quit` was a sync override of Textual 0.89's async `App.action_quit`** — the un-awaited `super()` coroutine never ran: ctrl+q muted the panel but never exited. Now awaits. Plus: `_t0` narrowed via assert-isinstance at the help use-site, and 3× `# pi-lens-ignore: python-sql-injection` (the rule misfires on `self.query(Widget)`; grep-proved zero SQL in app.py). | (fb32c89) |
| 35 | `pyrightconfig.json` | `extraPaths: ["."]` — kills 16× `reportMissingImports` on repo-root absolute imports in smoke_test.py (editor LSPs started outside the repo root). CLI pyright from root already resolved them; the config now matches runtime truth. | (fb32c89) |

F3 deviations (deliberate, lazy-ladder): row mini-metrics append dim after the name instead of pixel right-align (needs per-row containers; field order sel·glyph·name → metrics → unit·desc makes clipping eat the desc first). Detail sparkline is in-session RSS history (deque 24, resets on unit switch) — no persistent uptime/restart series exists to plot. Journal tail + 4s vitals tick gate on `self.display` (paused off-screen). `MemoryCurrent` sentinel (2^63) blanked — inactive units report systemd's "no memory" sentinel, not a real value. Smoke 52 → 60 checks.

## F4 Mic Lab rebuild — outcomes (589efda + f65a2a2; follow-up 2fc6a05)
- [open] **P0 oscilloscope/FFT spectrum impossible frontend-only** — engine exposes scalar `capture.rms`/`peak` only; no PCM/sample stream or FFT endpoint (`/debug/audio` → unknown path). Shipped honest rolling-RMS envelope instead. Fix path: add `/debug/audio` sample tap in engine, then real scope.
- [open] **No verified per-epoch loss telemetry** — `retrain_both_v3.py` prints no parseable `ep N/M loss X` line; log tail is ONNX noise. Train panel shows verified retrain-log lines only, no invented curve. Fix path: make retrain script emit structured epoch lines.
- [fixed] **F4 train menu clipped to 5 visible lines** — `#mlab-rail-wrap` was a compose() sibling of `#mlab-body` (own full row), starving the body to 18 rows. Nested rail into the Horizontal body → menu 23 visible lines, body 36. Caught by pty gate (i/esc asserts were blind to clipped text).
- [fixed] **Engine notify dropped on the floor** — lab messages ("set takes first: press 1..9") arrived but weren't shown; now surfaced in the scope hero status line with 6s decay.
- [known] **Pyright Textual false positives** — `query_one(...).renderable` / `StarlightApp.action_page` attribute findings are framework-typing artifacts, disposed false-positive; real numeric-parse paths hardened with `_f()`/`_i()` helpers.
- [known] **Frozen-snapshot caveat** — F4 golden frozen at idle state; live countdown/gate/needle states are dynamic by design and validated via pty gate instead.
- [fixed] **16 smoke Pyright `reportAttributeAccessIssue`** — untyped `query_one()` (returns `Widget`) accessing `.renderable`/`.lab`/`.option_count`. Fixed with typed queries (`Static`/`Label`/`OptionList`/`PipeChip`/`MicLabPage`/`SettingsPage`/`DoctorPage`), 0 diagnostics after. 2fc6a05.
- [known] **pty harness calibration drift** — F4 rebuild tripped 4 stale pty asserts: v1 copy (`pick a section`) superseded by the 210ad3a rebrand; 1.2s drains too short for the 0.3s-tick repaint; core-window 14k chars now clips the F1 sphere repaint after F4 (20k). Harness-only, not app bugs.

## F5 Settings rebuild — outcomes (61acbb6)

Receipt wall → three-pane control surface (rail | grouped knobs | detail). Registry untouched:
all 46 keys still come from `actions()`, every mutation still goes through `run()`.
- [fixed] **Groups interleaved → duplicate-ID crash** — grouping by *adjacent* section change
  mounted `#set-g-VOICES` 4× (registry order puts `wake`/`mic` between voice rows), so the first
  paint raised `MountError: widgets with the same ID`. Fixed with `_grouped()`: one canonical
  GROUP_ORDER pass, so a group is contiguous and its header mounts exactly once.
- [fixed] **21/46 rows falsely flagged "cfg≠live"** — the page compared `/stats` to `/config`
  as if they measured one thing: health `up` vs switch `on` is not drift. Added explicit channels
  (health / state / reading / value) + `disagrees()`, which only fires inside one channel. Real
  count on a healthy engine: 3. Gutter = config state, value cell = live channel, never both.
- [fixed] **`listen-all` butchered to `listen-`** — a mode row appended its wake score, so
  truncation ate the *config value*. Mode now keeps the room and the reading is dropped
  (`cfg ▸ reading` only when both fit).
- [fixed] **P10 `sovit s`** — was not the data (`tts_engine` = "sovits"), it was the 10-col pill
  slice. Labels are also no longer capped at 18 while the widest is 32; a format spec pads but
  never clips, so the label now truncates with `…` only when the column is genuinely narrow.
- [fixed] **P9 pink bleed** — `#set-list` gets an opaque `#05070A`; the nebula shows around the
  panes, not through the text. Kept in CSS (an earlier inline `set_styles` was both suppressed
  and redundant). Shader itself untouched: it is an intentional app-wide layer with `ctrl+s`.
- [known] **Pager replaced, not fixed** — page is now a `Widget` with per-row Statics in a
  `VerticalScroll` (the F3 recipe), so Textual scrolls the selection into view and the hand-painted
  `_top`/`_page`/`scroll_visible` block is gone. Cost: there is no blob `.renderable`, so gates read
  `paint_text()`; smoke's two F5 checks were retargeted (sections → groups) and the context-bar
  assertion moved from "Enter toggle" to "presets".
- [known] **Presets are sequential, not atomic** — `p` applies a bundle by calling `run()` per key,
  skipping keys already at target (re-apply is a no-op, proved by test). A mid-bundle failure leaves
  a half-applied bundle that is *visible* (↻ marks) rather than rolled back — chosen deliberately:
  rollback would need a second write path the engine does not expose.
- [known] **Sliders are read-only position bars** — `run()` steps forward via `cyc()`; there is no
  reverse POST and no set-to-absolute endpoint, so ←/→ advance rather than drag. The `┊` tick is the
  engine's own reference value, not a user default.
- [known] **`_post` ignores `TUI4_FROZEN`** (pre-existing; `_get` honours it). Only bites anything that
  calls `run()` under the snapshot gate — smoke calls it once for `refresh`, which is local-only. Not
  fixed here: making `_post` a no-op would silently break the one write-path test. Logged for the
  engine-side pass.
- [not-a-bug] **`thr` typo advisories (11×)** — `thr` is this file's threshold variable, not "the".
- Verification beyond the gates: clip probe at 126/120/90/60/44 cols → 0 clipped lines, no exception;
  keyboard sweep (collapse 46→35→46, `[`/`]` jump, `v`/`d` panes, `/wake` → 8 matches, `?`, `p`)
  all land; preset apply + 2-voice-guard abort checked against a stubbed `run()` so no live config
  was mutated. New `settings_f5_test.py` (7 invariant tests) is now part of the pytest gate.

## F6 Doctor rebuild — outcomes (12d7522)

Contradicting receipt wall → one-truth diagnostic surface. Part B P0–P6 shipped; P3 starfield
declined (see below).
- [fixed] **The headline contradiction (ASR ◉ up + "crit: parakeet-asr is down" on one screen)** —
  not two live readings disagreeing: `/sysmon` holds *historical* events, 24 and 60 min old, on a
  service that is up now (unit active, :8766 answers). The old page printed `alerts[-6:]` raw: no
  age, no reconciliation. Now `reconcile()` compares probe vs event through the engine's OWN
  re-alert cadence (`ALERT_COOLDOWN_S`, system_monitor.py): a live fault re-shouts every 300 s, so
  fresh-down-event + probe-up = **⚠ flap**, older-than-cooldown + probe-up = **○ recovered**, and
  `live_alerts()` drops it from LOG entirely. Rows and log share ONE constant — they cannot drift
  apart again. 11 pure invariant tests in `doctor_f6_test.py` (flap decay, idempotent re-reconcile,
  probe arity, unit table).
- [fixed] **Header triad vs body (recurring F2–F6 bug)** — two causes: (a) the triad published
  "all down" before the first poll landed, manufacturing a phantom conflict; it now claims only
  what rests on data. (b) the doctor asserts triad-vs-fresh-probes *in-render* and, if they ever
  disagree, names both sources ("header = 5s cache, rows = fresh probes") instead of silently
  showing two greens.
- [fixed] **"lat 0ms is a lie"** — it was never a lie, it was mislabelled: it's the :8760 /health
  loopback round-trip (legitimately ~1 ms), positioned where it reads as end-to-end voice latency.
  Renamed `api 1ms` across the flank (all 8 goldens re-stamped; 7 differ by that one word only).
- [fixed] **No remediation** — `enter` restarts the row's unit through the proven F3
  `ConfirmScreen` (`y` only). Proved with an intercepted `subprocess.run`: `n` issues 0 restarts,
  `y` issues exactly `systemctl --user restart parakeet-asr.service`. Uninstall-safe: unknown units
  hide the affordance.
- [fixed] **No history / severity ordering / detail** — `w` watch (20 s, auto-off when hidden)
  builds per-row verdict sparkline + flip count; rows sort fail→warn→ok; `d` detail explains every
  probe + its restart target; `x` saves a report. `moon ? / zt ?` → real keys (`moonlight`/`zero_two`).
- [known] **"bus down ⇒ everything blind" is FALSE** — verified against unit deps
  (`After=` only, no `Requires=`) and live :8760/events: orchestrator :8771 down blinds the
  holo-deck/web HUDs, NOT the voice loop. The doctor now says exactly that instead of implying a
  cascade that doesn't exist.
- [known] **P3 starfield-as-health declined** — the field is `fx.NebulaShader`, one app-wide ANSI
  environment shared by all 8 pages + login; there is no per-page starfield to wire. Painting
  health into it means a new F6-owned layer over the void and repaints every golden. Same class of
  decision as F5's P9 (opaque panes over shader surgery). Needs an explicit call, not a default.
- [known] **`r` no longer collapses the raw block** — the LOG section is short now (stale events
  filtered), so a collapse toggle would be ceremony. Raw ports/gpu/llm/heart stay visible under
  their header. Original P8 ask ("collapse") superseded, not ignored.
- [not-a-bug] **pty flake (1/4)** — "ESC at lab root → F1" failed once under three concurrent gate
  runs hammering the live engine; passes clean isolated and repeated. miclab code untouched by F6.
- Verification beyond gates: live render on the real engine (1 warn, ASR recovered, 0 stale crits,
  triad silent when agreeing), frames at 126/120/96/76/52 cols with no garbling, interaction sweep
  (move/detail/report/watch/esc→dash + watch auto-off), 0 restarts issued by any test.

## F7 Memory rebuild — outcomes (3623539)

Scope change map (client-side only; the engine was not touched):

| was | now | where it went |
| --- | --- | --- |
| `GET :8760/timeline` wall = the whole right pane | memory surface: constellation + recall + archive | right pane |
| same events, ungrouped | TURNS (VoiceLoopStart→VoiceLoopComplete) | right pane lower |
| — | raw event ring | behind `e` (debug overlay) |

- [fixed] **F7 showed the event bus under a MEMORY nameplate** — the page
 named for the vision's centerpiece rendered pipeline telemetry (the same
 wall F6 owns) and not one row of remembered content. Now: constellation
 from `GET :8771/memory/graph`, recall from `/memory/search?q=`, archive
 from `/memory/recent`, plus turn-grouped history. Live: 990 vault pages,
 10 recent entries, 100 events → 9 turns, recall → "Moonlight Engine
 Architecture".
- [fixed] **the 52+23=75 identity was a real unit lie, at the source** —
 `engines/voice/main.py` builds `turns_per_persona` from
 `len(_SHARED_HISTORY[p])`, which is a list of `{role, content}` MESSAGES,
 and then sets `total_msgs = sum(per.values())`. So the two labels were
 always the same number counting one thing. The engine key name is wrong
 and is read-only, so F7 stops repeating it: per-persona rows say "msgs in
 context", and the working set (live in prompt) is separated from the
 archive (on disk, 2274 lines) so the sum can no longer be read as turns.
- [fixed] **"100 events · last 60 min"** — two unrelated facts fused. The
 ring is `maxlen=100`; at 22:00 it held 100 events spanning 4.5 min, so
 the window label was false most of the day. The wall now states the cap.
- [fixed] **16-decimal confidence** (`0.5696610808372498`) → 2dp. Applies
 to confidence, speaker `score`, and `latency`.
- [fixed] **burst spam** — the old collapse only folded `ConfigChanged`;
 four stacked `✨ WakeDetected` rows survived. Collapse is now general:
 any same-name run renders once as `×N (first–last)`.
- [fixed] **stray trailing source labels** removed from the stats rows;
 the vault/bus line names its service instead of implying a cascade.
- [fixed] **recall search** — `⌕` typed query, results parsed from the
 bus's single multi-line string (the orchestrator returns `results: str`,
 not rows), then the constellation animates the recall: pulse → ring →
 candidates light in sequence → winner → lit path → decay. Scalar-only,
 15fps, stops on hide, terminates (asserted).
- [fixed] **turn grouping** — 45 flat rows were ~8 exchanges. Each turn is
 one row `[time] [persona glyph] you→her [⏱latency] [✓/✗]`, expandable to
 nest that turn's own pipeline events. `VoiceLoopComplete` already carries
 `transcript`/`response`/`latency`/`stage_ms`, so nothing was invented.
- [fixed] **bus down is named, not empty** — the sky says
 "bus :8771 down — the sky is dark, not empty" plus the start command.
 Verified live: with `starlight-engine` stopped, F7 degraded correctly and
 turn history kept working from `:8760`.
- [known] **`api 0ms` needs one line in `app.py`, deferred** — root cause
 is `int((perf_counter - t0) * 1000)` truncating sub-millisecond loopback
 `/health` RTT to `0`, which reads as "unmeasured/bus down" (the F6
 misread again). Fix is `f"api {'<1' if lat < 1 else lat}ms"` at
 `app.py:132`. Deferred because HEAD's `app.py` resolves to **0 active
 diagnostics** (12 findings are already suppressed by `.pi-lens.json` /
 inline ignores) while the edit gate reports the *raw* 25 — any insertion
 re-anchors those suppressions and the gate blocks the edit. Applying it
 means either a line-neutral edit or clearing 25 unrelated findings in a
 shared file. Recorded with the exact diff pending that call.
- [known] **F7 context-bar hint still lists the old keys** — same
 `app.py` blocker (`"memory": "R refresh   Esc dashboard   ? help"` should
 become `type ⌕ search / ↑↓ star / Enter recall / E raw events`). The page
 footer and BINDINGS already document the real keys, so the stale hint
 understates rather than lies.
- [known] **`dash.py:632` still prints `lat Nms`** — the F6 `lat`→`api`
 rename reached the topbar but not the F1 HARDWARE block, which renders
 the same `_last_latency_ms`. Same gate class (23 raw findings at HEAD).
- [not-a-bug] **pty "ESC at lab root → F1 page"** — reproduced with the
 F7 changes stashed, so it is not F7. It is live-engine contention: my own
 F6 doctor window polling `:8760` at 5s while the pty gate ran. Killed the
 window, pty passes 8/8 repeatedly.
- [not-a-bug] **engine.py findings** — 6 `unchecked-throwing-call` /
 `no-boolean-in-except` / urllib-audit findings on lines the F7 change
 never touched. Proved pre-existing by writing HEAD's content to a probe
 file and re-scanning (identical findings at the same sites). That is why
 `bus.py` owns the `:8771` transport instead: engine.py's HTTP surface
 stays one audited site and its legacy findings stay untouched.
- Verification beyond gates: live run against the real bus (990 nodes, 10
 recent, 100 events → 9 turns, 1 real recall hit), live bus-down degrade,
 frozen golden diff inspected line-by-line (raw TIMELINE wall gone,
 CONSTELLATION/HISTORY/banks present), pytest 44, smoke 68, pty 8.

## F8 STT rebuild — outcomes (5f54473)

- [fixed] **header ○ vs body ● on one metric** — F8's body probed
 :8766/health itself while the header's triad read ports["8765"] from
 app.py's poll; two probes, two moments, two glyphs. The body chip now
 reads `app._last_triad["asr"]` (main.py remaps 8765←8766, so it IS the
 same TCP probe — one writer) and the own probe survives only as the
 identity string (GPU parakeet / CPU sherpa), shown only when the triad
 says up. Live-checked: triad-down forces the offline line even with a
 stale in-memory backend.
- [fixed] **"p50 0ms / p95 0ms" unmeasured-as-instant** — no samples now
 renders `n/a (0 utts)`. Same disease as F6 `lat 0ms` / F7 conf 16dp.
- [fixed] **rms meant two numbers** — F8 showed raw int16 RMS ("284")
 while F4's /stats shows a 0–1 float. Normalize at the door: ring + VU
 carry `rms/28000`, displayed `0.51 rms (0–1)`, scale stated on the
 config strip. Detector internals unchanged (thresholds stay raw).
- [fixed] **dead hero box** — viz band: rolling waveform
 (▁▂▃▄▅▆▇█, 12s ring from the existing MicCapture chunks) over a VAD
 gate band (█ speech / · room tone via the adaptive _quiet_thr), state
 labeled. Bounded redraw, pauses when hidden (existing 5Hz timer).
- [fixed] **stats were dead text** — words/min added; latency sparkline
 kept; per-utt rows now carry `+{ms}ms · {n}w`.
- [fixed] **no A/B placement compare** — `B` arms / confirms (10s), then
 runs F3/F5's exact `asr_device` cycle (settings.run — systemctl
 stop/start of the two mutually-exclusive parakeet units). NO new
 endpoint; confirm-guard because a model load is ~90s.
- [fixed] **no config/device strip** — one dim line: backend · 16k ·
 chunk 1600 samples · mic {engine stats mic.current} · gate {vad
 state} · rms scale; plus a glyph legend (● live ○ idle ✗ down ◌
 linking ⏸ paused … hearing, | speech · room tone).
- [fixed] **no export** — `X` appends the session to
 `~/.local/state/starlight/tui/stt-bench.log` (doctor-report convention):
 session header + per-utt rows (time · +ms · words · text).
- [known] **P9 pink bleed unchanged** — the pink photo-bleed is
 `fx.NebulaShader`, one app-wide environment shared by all pages;
 F8's dark band is already void-correct but the shader is not
 page-scoped. Same declined call as F6/F7: needs an explicit decision,
 not a default (repaints every golden).
- [known] **word-confidence tint omitted (P3 optional)** — the
 parakeet WS payload carries {"partial"|"final"} only; no per-word
 confidence exists to tint. Would need an engine-side change (out of
 TUI scope).
- [known] **A/B delta column omitted** — the brief's "GPU 41ms vs CPU
 180ms" needs latency samples from the unit that is NOT running; honest
 option is a per-backend history persisted across swaps, which is a
 bigger feature than one session should smuggle in. The swap + placement
 tag + per-utt latency all exist; the delta rides on top later.
- [not-a-bug] **pty "ESC at lab root → F1" fail** — same live-engine
 contention flake as F7 (passes clean on immediate rerun, 8/8).
- Verification: ruff clean; pytest 44 (stt golden regenerated — frozen
 branch renders the new cfg/viz deterministically); smoke ALL PASS; pty
 8/8; live drive 11/11 (cfg strip fields, legend, waveform+gate bars,
 0–1 vu, w/min, n/a at 0 utts, triad-reconciled head incl.
 down-overrides-stale-probe, HEARING chip).
