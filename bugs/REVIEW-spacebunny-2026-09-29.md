# Code Review — `ocr review` × `openrouter/stealth/space-bunny-alpha`

- **Date:** 2026-09-29
- **Model:** `openrouter/stealth/space-bunny-alpha` (via omniroute)
- **Flags:** `--effort high --concurrency 1 --max-tokens 45000 --max-tools 80`
- **Range:** `a39b321..HEAD`
- **Batch 1 scope:** `pages/chat.py`, `pages/workers.py`
- **Result:** 10 findings, 0 items failed, ~4.6M tokens, 1h29m, 223 requests
- **Status:** batch 1 complete; batches 2–3 (miclab/app, settings) in flight

> This is the first automated batch that actually completed. Earlier attempts with
> `qwen3.8-27b:free` produced **0 findings across every run** — all items failed to
> either HTTP 429 credential cooldown or context compaction. See the run history note
> at the bottom of this file.

## Corroboration with the manual pass

Four of these ten were also found by manual line-by-line review
(`REVIEW-tui4-range-2026-09-28.md`), which is a strong signal they are real:

| ocr # | Manual ID | Agreement |
|-------|-----------|-----------|
| 1 `_pending_reply` | **T4-001** | same root cause, same line |
| 2 rail cache key | manual "also noted" | same |
| 4 `_toggle_worker` thread | **T4-005** | same; ocr additionally found the discarded return code |
| 5 `gkey` discarded | **T4-003** | same |
| 7 confirm TOCTOU | manual "also noted" | same; ocr elevates it to a bug — correct |
| 10 `settings.run()` sync | manual "also noted" | same |

**New findings not in the manual pass:** #3 (stale sparklines), #6 (`TimeoutExpired`
escapes), #8 (hidden row still actionable), #9 (eager `query_one` in worker thread).

---

## F1 — `_pending_reply` leaks across turns *(bug · medium)*

`pages/chat.py:444-445`

`_pending_reply` is only cleared on the success path. A turn that emits `ReplyText`
(sets the flag) and then ends with `VoiceLoopError` — whose branch only resets
`_turn_active`/`_llm_done` — leaves the flag `True` into the next turn. The next
`VoiceLoopComplete` takes the "reply already rendered" path and silently drops the
reply text (only the metrics strip prints).

**Fix:** clear the flag on every terminal path, including `VoiceLoopError`.

*Corroborates T4-001.*

## F2 — rail cache key omits `head` *(bug · low)*

`pages/chat.py:342-344`

The cache key is `body`, but the rendered text is `head + body`, and `head` embeds
`turn_count`, which increments every `/perf` turn while `avg_*`/`best`/`worst` are
averaged over the last 20 turns. On a steady-latency conversation `body` stops
changing while `n` does → stale turn count.

```diff
- if body != self._rail_cached:
-     self._rail_cached = body
-     self.query_one("#rail-body", Static).update(head + body)
+ rendered = head + body
+ if rendered != self._rail_cached:
+     self._rail_cached = rendered
+     self.query_one("#rail-body", Static).update(rendered)
```

*Corroborates a manual "also noted" item.*

## F3 — sparklines never cleared *(bug · low)*

`pages/chat.py:353-356`

If `turns` is empty the ring was reset (`lat == []`) but `#spark-lat` keeps plotting
the previous session's latencies; if a turn has no `llm_ttft_ms`, `any(ttft)` is False
and `#spark-ttft` keeps the old TTFT curve.

```diff
  if lat:
      self.query_one("#spark-lat", Sparkline).data = lat
+ else:
+     self.query_one("#spark-lat", Sparkline).data = []
  if ttft and any(ttft):
      self.query_one("#spark-ttft", Sparkline).data = ttft
+ else:
+     self.query_one("#spark-ttft", Sparkline).data = []
```

## F4 — `_toggle_worker` touches UI off the event loop *(bug · high)*

`pages/workers.py:476-484`

Runs in `@work(thread=True)` but calls `self._flash(...)` and `self.action_refresh()`
directly. `StarlightApp.flash` mutates `_speak_msg` and calls `set_timer()` — both
UI-thread-only MessagePump APIs; registering a timer from a non-event thread can raise
or lose the callback. Every other page marshals with `call_from_thread`
(e.g. `settings.py:1821`).

**Also:** the `systemctl` return code is discarded, so a failed start/stop is still
acknowledged with `✓`.

```diff
- subprocess.run(["systemctl", "--user", verb, unit], capture_output=True, text=True, timeout=15)
+ res = subprocess.run(["systemctl", "--user", verb, unit], capture_output=True, text=True, timeout=15)
  ...
- self._flash(f"{unit}: {e}")
+ self.app.call_from_thread(self._flash, f"{unit}: {e}")
- self.action_refresh()
- self._flash(f"{unit} {verb} ✓")
+ if res.returncode != 0:
+     self.app.call_from_thread(self._flash, f"{unit} {verb} ✗ {res.stderr.strip()[:60]}")
+ else:
+     self.app.call_from_thread(self._flash, f"{unit} {verb} ✓")
+ self.app.call_from_thread(self.action_refresh)
```

*Corroborates T4-005; adds the swallowed return code.*

## F5 — `gkey` computed then discarded *(bug · medium)*

`pages/workers.py:318-320`

`_status_of` returns a multi-part word (`"running · not-enabled-at-boot"`) or a state
word (`"activating"`, `"reloading"`) for which `_GLYPH` has no entry → falls through to
`"idle"` (dim ○) instead of `warn` (▲), exactly the state it was meant to signal.

```diff
  word, gkey = self._status_of(idx)
- glyph = STATUS_GLYPH[_GLYPH.get(word, "idle")]
+ glyph = STATUS_GLYPH[gkey]
```

*Corroborates T4-003.*

## F6 — `nvidia-smi` timeout escapes the probe *(bug · medium)*

`pages/workers.py:206-207`

Only `OSError` is caught. `subprocess.run(..., timeout=5)` raises
`subprocess.TimeoutExpired` (not an `OSError`) when the driver hangs, which escapes
`action_refresh` **before** `call_from_thread(self._render_all)` — the list keeps stale
states and the detail pane is never repainted until the next tick.

```diff
- except OSError:
+ except (OSError, subprocess.SubprocessError):
      self._vram = {}
```

## F7 — confirm guard is bypassable *(bug · medium)*

`pages/workers.py:461-463`

The confirmation captures `unit`/`verb`, but on confirm it calls `_toggle_worker()`,
which re-reads `self._sel` **and** recomputes the verb. The row list stays navigable
while the modal is up (bindings live on `WorkersPage`), so moving the cursor after
confirming can start/stop a different unit than the one approved.

```diff
  def cb(result: bool | None) -> None:
      if result:
-         self._toggle_worker()
+         self._toggle_worker(self._sel, unit, verb)
```

*Corroborates a manual "also noted" item.*

## F8 — hidden row remains actionable *(bug · medium)*

`pages/workers.py:458-459`

`action_toggle_selected` / `action_place` act on `self._sel` without checking it is
visible. `on_input_changed` only re-anchors `_sel` when `vis` is non-empty, so a filter
matching nothing (e.g. `"zz"`) leaves the previous row selected though hidden — Enter
then starts/stops or re-places a service the user cannot see.

```diff
+ vis = self._visible()
+ if not vis or self._sel not in vis:
+     self._flash("no row selected")
+     return
  unit = SERVICES[self._sel][2]
```

## F9 — widget lookup evaluated in the worker thread *(bug · medium)*

`pages/workers.py:399-400`

```python
self.app.call_from_thread(self.query_one("#wd-journal", Static).update, text)
```

The argument is evaluated **before** `call_from_thread` is invoked, so
`query_one` still touches the widget tree off the event loop.

```diff
+ def _paint(t: str = text) -> None:
+     self.query_one("#wd-journal", Static).update(t)
+ self.app.call_from_thread(_paint)
```

## F10 — `settings.run()` blocks the event loop *(bug · medium)*

`pages/workers.py:494-496`

Invoked synchronously on the event loop; the Settings page runs the same registry
action inside `@work(thread=True)`. A device swap that restarts ASR/LLM units plus
health probes freezes the Workers page for the duration.

```diff
- ack = settings.run(key, app=self.app)
- self.action_refresh()
- self._flash(ack or f"{grp} placement → {key}")
+ @work(thread=True, exclusive=True, group="place")
+ def _do_place(self, key: str, grp: str) -> None:
+     ack = settings.run(key, app=self.app)
+     self.app.call_from_thread(self.action_refresh)
+     self.app.call_from_thread(self._flash, ack or f"{grp} placement → {key}")
```

*Corroborates a manual "also noted" item.*

---

## Run history note — why earlier batches produced nothing

| Run | Model | Scope | Result |
|-----|-------|-------|--------|
| 88c5c4f7 | `qwen3.8-27b:free` | 7 files, effort high | 0 findings — 6/7 failed (429 + deadline) |
| 949c1a95 | `qwen3.8-27b:free` | 7 files, effort high | 0 findings — all failed: **context compaction** |
| A | `qwen3.8-27b:free` | chat+workers | 0 findings — 429 cooldown + compaction |
| B | `qwen3.8-27b:free` | miclab+app | 0 findings — 429 cooldown (2.77M tokens) |
| **1** | **`space-bunny-alpha`** | **chat+workers** | **10 findings, 0 failed** |

Two things fixed it:

1. **Model** — `space-bunny-alpha` never hit a 429 across 223 requests, while
   `qwen3.8-27b:free` entered credential cooldown constantly under the same load.
2. **Grouping** — 7 files got packed into one LLM subtask, which blew the context
   window ("Context compression exceeded threshold … main_task did not complete").
   With ≤2 files / <1000 changed lines, ocr logs
   `Skipping LLM grouping … reviewing per file`, which is what it takes to finish.
