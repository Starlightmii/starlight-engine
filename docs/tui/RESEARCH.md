# TUI / Terminal-UI Design Research (2026-09-03)

Vendor-standard + practitioner principles, with an audit of our voice TUI.
Sources fetched and vendored in `docs/tui/`.

## Sources

1. **Monospace Design TUI** (coreyt/monospace-design-tui, v0.3.0) — a
   prescriptive design standard for terminal apps, in the spirit of Apple HIG /
   Material but for TUIs. Draws on IBM CUA (1987), Norton Commander, Turbo
   Vision, and modern tools (btop, lazygit, k9s, Helix).
   - `docs/tui/monospace-tui-design-standard.md` (62 KB, 12 sections)
   - `docs/tui/monospace-tui-rendering-reference.md` (51 KB, Box-drawing, SGR,
     8 named palettes, sparkline encoding, component measurements)
   - Website: coreyt.github.io/monospace-design-tui — has a Textual appendix,
     a `TUI-DESIGN.md` template, and a `mono-designer` lint tool.
2. **"The Terminal Renaissance"** (hyperbliss.tech, 2026-04) — practitioner
   principles from real Ratatui/Ink/Textual apps (Opaline, Git-Iris, Vigil).

## The rules that matter for our TUIs (voice_tui, moonvoice, future pages)

**Layout**
- Three-region layout: left rail (nav, 8–20 cols) / center (content) /
  right (contextual info). Footer strip occupies the bottom 1–2 rows.
- §1.4: footer key strip MUST show all keys available in the *current
  context*, MUST update on context change, never hidden. (We already do this
  on F4 — per-state key hints.)
- §1.5: must survive 80×24; design for 120×40. §1.6: handle SIGWINCH resize
  without restart, re-render within 100 ms.

**Keyboard (§2)**
- §2.2: every action has BOTH an F-key and a common key; F-keys never
  required. Single-letter bindings MUST be case-insensitive (`r` ≡ `R`),
  display only lowercase in the footer. *(We violated this — fixed
  e589585: F4 command keys now case-folded; input mode intentionally stays
  case-sensitive.)*
- §2.1/§3: ESC always means back/cancel — the keyloop must not pre-empt it.
  *(Our original bug. Now: ESC checked first, back-stack input→menu→root→F1.)*
- Tier-1 global keys: F1 help / `?`, Esc back, F5 refresh / `r`, Tab /
  Shift+Tab field nav, Enter confirm, Space toggle, `q` quit, `/` search.

**States (§8)**
- Every interactive element renders: enabled, focused (reverse video or
  `[▸ ◂]` brackets), hovered, pressed (≤100 ms flash), selected (`[X]`),
  disabled (dim but NEVER hidden — §8.3, discoverability), error (red + text).
- §8.2 focus invariant: exactly ONE element focused at all times; focus
  returns to the previously focused element when a dialog closes.

**Color (§5)**
- Semantic only, never decorative: green=healthy, red=error, yellow=caution,
  gray=disabled — always paired with a symbol (§R3.4 status: `◉ ✓` / `✗ ●` /
  `⚠ ▲` / `○ —`) so color-independence survives. If stripping color makes the
  app unusable, the design is broken.
- §R3.4 named palettes all map to 5 semantic roles (primary/secondary/
  tertiary/error/neutral). Default palette: fg 75, bg 235; status 40/196/
  220/240. Monochrome palette = the degradation path.

**Motion (§10)**
- 4 tiers: instant (key echo) / fast 50–100 ms (press feedback) / medium
  150–250 ms (expand/collapse) / slow 300–500 ms (page transitions).
- §10.2: long operations get progress feedback; the UI never freezes —
  Esc must always get you back to a responsive interface (async everything).

**Workflow archetypes (§12)** — miclab is a blend:
- §12.1 Wizard (record flow): intro → steps → confirmation; linear, skippable.
- §12.3 Monitor-Respond (main dashboard): live metrics + alert-driven action.
- §12.5 Drill-Down: our back-stack breadcrumb = §R10.2 breadcrumb trail.
- §12.7 Review-Approve (wake-score promotion gate): queue + approve/reject.

**Practitioner principles (Renaissance post)**
- Spatial consistency: panels don't move, tabs stay in order — layout shuffles
  reset the user's mental map.
- Keyboard-first, mouse-optional: optimize for keys, but clicks must work.
- Progressive disclosure, 3 tiers: footer shows 3–5 keys (always), `?` overlay
  shows everything (on demand), docs for the rest. "Beginners see the floor,
  experts find the ceiling."
- Contextual intelligence: keybindings/status/help change with focus and state.

## Framework choice for contributors (2026-09-03, GitHub API 2026-07/09)

| Framework | Stars | Forks | Contributors | License | Lang |
|---|---|---|---|---|---|
| **Textual** | 37.1k | **1,327** | ~192 | MIT | Python |
| Ratatui | 22.5k | 762 | ~295 | MIT | Rust |
| Bubble Tea | 44.8k | 1,308 | ~163 | MIT | Go |
| Ink | 39.8k | 1,045 | — | MIT | TS |

**Chosen: Textual.** Reasons, from the 2026 deep-dives (youngju.dev matrix:
"Python → Textual … internal tools, fast prototype, least boilerplate";
teliaz.com verdict: "prototype quickly in Python or need browser and
terminal from the same codebase — Textual is unmatched"):
- Starlight is Python; the language-ecosystem rule maps Python → Textual.
- CSS engine: styling lives in .tcss files — looks are maintained without
  touching Python logic; web-flavored contributors ramp fastest.
- Widget tree + message passing = React-like component model, the model
  most new contributors already know.
- Only framework with `textual serve` — same app in browser via WASM;
  contributors can screenshot/devtools without a terminal setup.
- Trade-offs accepted: Python overhead at very high refresh rates
  (irrelevant at dashboard meter rates), faster API churn than Ratatui
  (mitigate: pin the version in pyproject + document it for contributors).

## Audit of voice_tui F4 (post-fix)

| Spec rule | Status |
|---|---|
| §2.2 case-insensitive commands | ✅ fixed e589585 |
| Esc = back, never swallowed | ✅ fixed 005717c |
| §1.4 contextual footer hints | ✅ (per-state hints) |
| §R10.2 breadcrumb trail | ✅ (chrome row) |
| §10.2 progress on long ops | ✅ (wizard progress bar + spinner) |
| §8.3 disabled visible, not hidden | ⚠️ partial — some menu items hide |
| §9.5 min contrast / color pairing | ⚠️ not audited |
| 80×24 degradation | ❓ untested |
| `?` full-help overlay (F4) | ❌ missing — cheap add, next pass |
