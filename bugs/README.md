# Bugs & Issue Reports

Central collection of every bug / issue report for Starlight. New reports go
here; this folder is the index.

Source documents are **copied** in, so a copy can drift from its origin — the
`Source` line in each table says where it came from and when it was copied.

---

## Index

### Code-review findings (automated)

| Report | Date | Method | Scope | Findings |
|--------|------|--------|-------|----------|
| [REVIEW-zen-settings-2026-09-29.md](REVIEW-zen-settings-2026-09-29.md) | 2026-09-29 | `ocr review` · `opencode-zen/space-bunny-free` · effort=high→medium (resumed) | `a39b321..HEAD` — `pages/settings.py` (F5) | 7 (6 med, 1 low) |
| [REVIEW-qwen-bus-stt-2026-09-29.md](REVIEW-qwen-bus-stt-2026-09-29.md) | 2026-09-29 | `ocr review` · `openrouter/qwen/qwen3.8-27b:free` · effort=medium | `a39b321..HEAD` — `bus.py` (+ `stt.py` failed) | 2 (1 med, 1 low) |
| [REVIEW-spacebunny-2026-09-29.md](REVIEW-spacebunny-2026-09-29.md) | 2026-09-29 | `ocr review` · `openrouter/stealth/space-bunny-alpha` · effort=high | `a39b321..HEAD` — chat + workers (batch 1 of 3) | 10 (1 high, 6 med, 3 low) |
| [REVIEW-tui4-range-2026-09-28.md](REVIEW-tui4-range-2026-09-28.md) | 2026-09-28 | manual line-by-line | `a39b321..HEAD` (F2/F3/F4 TUI) | 5 (2 high, 2 med, 1 low) |
| [REVIEW-tui_shoot-2026-09-28.md](REVIEW-tui_shoot-2026-09-28.md) | 2026-09-28 | `ocr review` · `openrouter/qwen/qwen3.8-27b:free` · effort=high | `scripts/tui_shoot.py` | 4 (3 bug, 1 style) |

Raw tool output: [`ocr-review-tui_shoot-2026-09-28.raw.txt`](ocr-review-tui_shoot-2026-09-28.raw.txt)

**Run history:** batches with `qwen3.8-27b:free` on multi-file ranges produced
**0 findings** every time (HTTP 429 credential cooldown + context compaction).
Batches with `space-bunny-alpha` also failed on batches 2–3 for the same reason.
What works: **≤2 files per batch**, `--max-tokens 60000`, `--effort medium`.
See the tables at the bottom of `REVIEW-spacebunny-2026-09-29.md` and
`REVIEW-zen-settings-2026-09-29.md`.

### Coverage so far

| File | Reviewed by | Status |
|------|-------------|--------|
| `pages/chat.py`, `pages/workers.py` | space-bunny-alpha | ✅ 10 findings |
| `pages/settings.py` | opencode-zen/space-bunny-free | ✅ 7 findings |
| `bus.py` | qwen3.8-27b:free | ✅ 2 findings |
| `pages/stt.py` | qwen3.8-27b:free | ❌ failed — 502/DNS, **never reviewed** |
| `pages/memory.py` (+748) | — | ⬜ **not reviewed** |
| `pages/doctor.py` (+492) | — | ⬜ **not reviewed** |
| `pages/miclab.py` (+393) | — | ⬜ **not reviewed** |
| `app.py`, `core.py`, `engine.py` | — | ⬜ **not reviewed** |

### Issue logs

| Report | Source | Scope |
|--------|--------|-------|
| [TUI-ISSUES.md](TUI-ISSUES.md) | `docs/tui/TUI-ISSUES.md` (copy) | TUI v4 — open / known / not-a-bug / fixed |
| [PROJECT_REPORT.md](PROJECT_REPORT.md) | `PROJECT_REPORT.md` (copy) | §9 *Issues & Bottlenecks* — project-wide |

---

## Open findings — quick view

From `REVIEW-zen-settings-2026-09-29.md` (settings.py / F5) — 3 of 7 spot-checked, all correct:

| ID | Sev | Where | One-liner |
|----|-----|-------|-----------|
| S1 | medium | `settings.py:1600` | `query("#set-row")` selects by ID but rows mount with `classes=` → nothing removed, then `DuplicateIds` |
| S2 | medium | `settings.py:1642` | `_sel_keys` ignores collapsed/filtered rows → `enter` runs a hidden setting |
| S3 | medium | `settings.py:1994` | `refresh_rows()` mutates the DOM from a `@work(thread=True)` worker |
| S4 | medium | `settings.py:1999` | Failed key in a preset bundle swallowed → partial apply reported as full success |
| S5 | medium | `settings.py:664` | `/tmp` mode-mirror write failure swallowed; still returns `✓` |
| S6 | low | `settings.py:839` | `PILLS["llm_mode"]` order ≠ `run()`'s cycle → highlight jumps two positions |
| S7 | medium | `settings.py:1449` | Hyphens stripped from `cur` but not `opts` → `hit_of()` never matches |

From `REVIEW-qwen-bus-stt-2026-09-29.md` (bus.py) — both spot-checked, both correct:

| ID | Sev | Where | One-liner |
|----|-----|-------|-----------|
| B1 | medium | `bus.py:39` | `recent(limit=…)` is a no-op — server hardcodes `entries[-10:]` |
| B2 | low | `bus.py:28` | Port hardcoded to 8771 while the engine honours `ENGINE_PORT` → routes 404 after override |

From `REVIEW-spacebunny-2026-09-29.md` (batch 1: chat + workers) — ★ = also found by manual pass:

| ID | Sev | Where | One-liner |
|----|-----|-------|-----------|
| F4 ★ | high | `pages/workers.py:476` | `_toggle_worker` touches UI off the event loop **and** discards the `systemctl` return code, so failures print `✓` |
| F1 ★ | medium | `pages/chat.py:444` | `VoiceLoopError` never clears `_pending_reply` → next reply's text is dropped |
| F5 ★ | medium | `pages/workers.py:318` | `gkey` computed then discarded — activating/not-enabled render ○ idle |
| F6 | medium | `pages/workers.py:206` | `subprocess.TimeoutExpired` escapes the nvidia-smi probe, skipping the repaint |
| F7 ★ | medium | `pages/workers.py:461` | Confirm dialog TOCTOU — cursor can move, toggling a different unit than approved |
| F8 | medium | `pages/workers.py:458` | Filter matching nothing leaves a hidden row selected; Enter acts on it |
| F9 | medium | `pages/workers.py:399` | `query_one(...)` evaluated eagerly in the worker thread before `call_from_thread` |
| F10 ★ | medium | `pages/workers.py:494` | `settings.run()` runs synchronously on the event loop, freezing the page |
| F2 ★ | low | `pages/chat.py:342` | Rail cache key omits `head` → stale `turn_count` |
| F3 | low | `pages/chat.py:353` | Sparklines never cleared when data empties — old session's curve stays |

From `REVIEW-tui4-range-2026-09-28.md` (manual pass, not yet covered by a completed ocr batch):

| ID | Sev | Where | One-liner |
|----|-----|-------|-----------|
| T4-001 | high | `pages/chat.py:399-401` | `VoiceLoopError` never clears `_pending_reply` → next reply's text is silently dropped |
| T4-002 | high | `pages/miclab.py` `_takes()` | `f[:-12]` but `.score.json` is 11 chars → take names lose their last digit |
| T4-003 | medium | `pages/workers.py:319,350` | `_status_of`'s `gkey` discarded — activating/not-enabled render ○ and count as "down" |
| T4-004 | medium | `app.py` `action_debug_dump` | Raw syslog data fed into `Text.from_markup` — swallowed, or `MarkupError` |
| T4-005 | low | `pages/workers.py` `_toggle_worker` | `flash()` from a worker thread; `_journal` in the same file uses `call_from_thread` |

From `REVIEW-tui_shoot-2026-09-28.md` (screenshot harness):

| ID | Sev | Where | One-liner |
|----|-----|-------|-----------|
| B-001 | high | `scripts/tui_shoot.py:39` | `_CLIP_RE` never matches — line-ID extraction is dead code |
| B-002 | medium | `scripts/tui_shoot.py:58` / `:215` | Row indices use different constants/origins → colours off by one row |
| B-003 | low | `scripts/tui_shoot.py:276-277` | Failed PNG rasterization reported as success; stale file reused |
| S-001 | low | `scripts/tui_shoot.py:45` | `rstrip("a-zAZ%")` doesn't strip units despite the docstring |

TUI issue log carries its own numbering (see `TUI-ISSUES.md`, currently items 4–27).

---

## Conventions

- **Severity:** `high` / `med` / `low`
- **Status:** `open` / `known` (real, not fixing now) / `not-a-bug` (investigated) / `fixed`
- File naming: `REVIEW-<scope>-<YYYY-MM-DD>.md` for automated reviews,
  `<AREA>-ISSUES.md` for hand-maintained logs.
- Findings must be verified against the source before filing — no speculative
  or style-only noise beyond what is labelled `style`.

## Not included

`VERIFICATION_REPORT.md` (repo root) contains no bug/issue sections, so it was
not copied here. Move it in if that changes.

---

## Fix pass 2026-10-09

Disposition of every finding above: [FIX-LOG-2026-10-09.md](FIX-LOG-2026-10-09.md).
Fixed: all code findings in the REVIEW-* reports, plus TUI-ISSUES #4, #5, #6, #17.
Not a bug: #18. Left for a decision: #7, #8, #9.
