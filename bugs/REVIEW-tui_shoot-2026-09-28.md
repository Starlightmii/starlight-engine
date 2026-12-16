# Code Review — `scripts/tui_shoot.py`

- **Date:** 2026-09-28
- **Tool:** `ocr review` (open-code-review)
- **Model:** `openrouter/qwen/qwen3.8-27b:free`
- **Effort:** high (`--effort high --max-tokens 60000 --max-tools 200`)
- **Scope:** `scripts/tui_shoot.py` (+287, untracked) — the only changed file at review time
- **Result:** 4 findings (3 bugs, 1 style) · 47 requests, 61 tool calls, 0 failed items
- **Raw output:** [`ocr-review-tui_shoot-2026-09-28.raw.txt`](ocr-review-tui_shoot-2026-09-28.raw.txt)
- **Session:** `68154a97-e437-4ce8-ba6d-4bd3dc85f903`

All four findings were independently verified against the source before filing.

---

## B-001 — `_CLIP_RE` can never match, so line-ID extraction is dead code

| | |
|---|---|
| **Where** | `scripts/tui_shoot.py:39`, used at `:97` and `:140` |
| **Severity** | **high** |
| **Status** | open |

```python
_CLIP_RE = re.compile(r"clip-path:url\(#.*-line-(\d+)\)")
```

Textual emits the attribute **quoted**: `clip-path="url(#terminal-line-0)"` (verified against
`engines/voice/tui4/__snapshots__/test_snapshots/test_page_golden[chat].svg`). The pattern requires
the literal prefix `clip-path:url(`, but the real text has `="` between `clip-path` and `url(`.
`attrs.replace(" ", "")` at the call sites only removes spaces — it does not remove the quotes or the
`=` — so the search never succeeds.

Confirmed by execution:

```
_CLIP_RE.search('class="c" clip-path="url(#terminal-line-7)"')  -> None
_CLIP_RE.search(s.replace(' ', ''))                             -> None
```

**Impact:** every row silently falls back to the y-coordinate estimate in `_row_index`, defeating
exactly the mechanism the comment at `:37-38` describes as the source of truth for keeping 24fps
animation frames from bleeding into one visual row.

**Fix:**

```python
_CLIP_RE = re.compile(r'clip-path="url\(#.*?line-(\d+)\)"')
```

(or strip quotes from `attrs` before applying the pattern).

---

## B-002 — Row fallback misaligned with `_bg_rects`, colours land on the wrong row

| | |
|---|---|
| **Where** | `scripts/tui_shoot.py:58` vs `:215` |
| **Severity** | medium |
| **Status** | open |

The two row-derivation paths use different constants *and* different origins:

```python
# :58  (text rows, fallback path)
return int(digit) if digit is not None else int(round(_num(y_raw) / 24.0))

# :215 (_bg_rects)
row = int(round(_num(y) / 24.4))
```

In the actual Textual SVG, text baselines are `y = 20 + 24.4n` while chip rects are `y = 1.5 + 24.4n`.
So `round((20+24.4n)/24.0)` → row `n+1`, but `_bg_rects` uses `round((1.5+24.4n)/24.4)` → row `n`.

**Impact:** in `svg_to_text`, `bgs.get(row, [])` attributes each row's chip colours to the adjacent
row across the whole frame. Separately, the `24.0` divisor vs the real `24.4` line step accumulates
0.4 px/row — near row ~40 of a 46-row capture the rounding tip inserts a spurious blank row in
`.screen`/`.txt`.

**Fix:** resolve B-001 so the clip-path line id is actually used, or map both text and rects from the
same cell boundary, e.g. `int((y - 1.5) // 24.4)` instead of dividing baselines by two different
constants.

---

## B-003 — `rsvg-convert` failures swallowed while success is printed

| | |
|---|---|
| **Where** | `scripts/tui_shoot.py:276-277` |
| **Severity** | low |
| **Status** | open |

```python
subprocess.run(["rsvg-convert", "-w", "1600", str(svg),
                "-o", str(svg.with_suffix(".png"))], check=False)
...
print(f"wrote {svg.stem}.png/.screen/.txt")
```

`check=False` with no returncode inspection, while the loop unconditionally reports success.

**Impact:** the output dir (`~/.cache/starlight/tui_shots/round_live`) persists across runs, so a
failing rasterization leaves the *previous* round's stale `.png` in place while the log claims a
fresh PNG was written — misleading for the vision agent this PNG is meant to feed.

**Fix:** check `subprocess.run(...).returncode` (or use `check=True` inside `try/except`) and
report/skip per file on failure; optionally delete the stale `.png` before rasterizing.

---

## S-001 — `rstrip("a-zAZ%")` is a character set, not a range

| | |
|---|---|
| **Where** | `scripts/tui_shoot.py:45` |
| **Severity** | low (style) |
| **Status** | open |

```python
cleaned = (raw or "").strip().rstrip("a-zAZ%")
```

Strips only the individual characters `{a, -, Z, A, %}` — the intended `"A-Z"` range is missing its
hyphen, and the unit characters `p`, `x`, `e`, `m`, `t` are not in the set at all, so real unit
suffixes (`px`, `em`, `pt`) are never stripped as the docstring at `:44` claims.

Harmless today because Textual's SVG coordinates carry no units, but it silently mis-parses a value
like `"12px"` into garbage and falls back to the default.

**Fix:** `rstrip("a-zA-Z%")`, or better, a regex-based unit strip that actually removes known units.

---

## Summary

| ID | Sev | Where | One-liner |
|----|-----|-------|-----------|
| B-001 | high | `:39` | `_CLIP_RE` never matches — line-ID extraction is dead code |
| B-002 | medium | `:58` / `:215` | Row indices computed with different constants/origins → colours off by one row |
| B-003 | low | `:276-277` | Failed PNG rasterization reported as success; stale file reused |
| S-001 | low | `:45` | `rstrip("a-zAZ%")` doesn't strip units despite the docstring |

Fix B-001 first — B-002's preferred remediation depends on it.
