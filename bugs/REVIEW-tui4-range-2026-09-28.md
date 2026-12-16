# Code Review — TUI v4 range `a39b321..HEAD`

- **Date:** 2026-09-28
- **Range:** `a39b321..HEAD` (F2 telemetry/rail · F3 workers rebuild · F4 miclab)
- **Scope:** 7 files, +1488/-476 (1037 changed Python lines)
- **Method:** manual line-by-line review of every hunk in the range
- **Status:** 5 findings, all verified against source

> A parallel `ocr review` run at `--effort high` on the same range is still in
> flight; its findings will be appended to this file when it completes.

| ID | Sev | File | Line | Summary |
|----|-----|------|------|---------|
| T4-001 | high | `pages/chat.py` | 399–401, 444 | Stale `_pending_reply` after `VoiceLoopError` suppresses the next reply text |
| T4-002 | high | `pages/miclab.py` | ~256 | `f[:-12]` strips one char too many — take names drop their last digit |
| T4-003 | medium | `pages/workers.py` | 319–320, 350–351 | `_status_of`'s glyph key is discarded; activating/not-enabled render as idle and count as "down" |
| T4-004 | medium | `app.py` | `action_debug_dump` | Raw syslog data interpolated into a Rich markup string — silently swallowed, can raise `MarkupError` |
| T4-005 | low | `pages/workers.py` | `_toggle_worker` | `flash()` called directly from a worker thread, unlike `_journal` in the same file |

---

## T4-001 — Stale `_pending_reply` swallows the next reply

| | |
|---|---|
| **Where** | `engines/voice/tui4/pages/chat.py:399-401` (reset path), `:444` (use) |
| **Severity** | **high** |
| **Status** | open |

`_pending_reply` has exactly three sites: initialised at `:252`, set `True` on
`ReplyText` at `:423`, cleared `False` on `VoiceLoopComplete` at `:456`.
**Nothing clears it on `VoiceLoopError`.**

```python
# :399
elif name in ("VoiceLoopComplete", "VoiceLoopError"):
    self._turn_active = False
    self._llm_done = False          # ← _pending_reply not touched
```

**Failure sequence:**

1. `ReplyText` arrives → text rendered, `_pending_reply = True`
2. The turn then fails → `VoiceLoopError` (no `VoiceLoopComplete` follows)
   → `_pending_reply` stays `True`
3. Next turn takes the text path (documented behaviour: the engine emits
   `VoiceLoopComplete` with **no** `ReplyText` — see the comment at `:434-442`)
4. `:444` `if not self._pending_reply:` → **False** → `log.write(_line(...))`
   is skipped

**Result:** the reply body is never written to the transcript; the turn prints
only a metrics strip with no text. The stale flag is never recovered, so it
persists for as long as no `VoiceLoopComplete` runs.

**Fix:** clear it alongside the other turn flags:

```python
elif name in ("VoiceLoopComplete", "VoiceLoopError"):
    self._turn_active = False
    self._llm_done = False
    self._pending_reply = False     # add
```

(or clear it in the `VoiceLoopError` branch only, if a late
`VoiceLoopComplete` can still legitimately follow an error).

---

## T4-002 — `f[:-12]` drops the last character of the take name

| | |
|---|---|
| **Where** | `engines/voice/tui4/pages/miclab.py`, in `_takes()` |
| **Severity** | **high** |
| **Status** | open |

```python
out.append({"name": f[:-12], ...})   # f = "<stem>.score.json"
```

`len(".score.json") == 11`, not 12.

```
'moonlight_002.score.json'  →  f[:-12] == 'moonlight_00'    # wrong
                               f[:-11] == 'moonlight_002'   # correct
```

Verified against real filenames on this host:
`~/.hermes/moonlight-voice/data/wakewords/miclab/moonlight/moonlight_002.score.json`

**Result:** every take in the board (`#mlab-takes`) is displayed with its final
digit/character missing — `moonlight_002` reads `moonlight_00`, colliding
visually with the row below.

**Fix:** `f[:-len(".score.json")]` (or `f.removesuffix(".score.json")`).

---

## T4-003 — `_status_of` glyph key discarded; composite word used as a lookup key

| | |
|---|---|
| **Where** | `engines/voice/tui4/pages/workers.py:319-320` and `:350-351` |
| **Severity** | medium |
| **Status** | open |

`_status_of()` returns `(word, gkey)`, but **both** callers throw `gkey` away
and re-derive a glyph from `word`:

```python
word, gkey = self._status_of(idx)
glyph = STATUS_GLYPH[_GLYPH.get(word, "idle")]   # gkey never read
```

with

```python
_GLYPH = {"running": "ok", "failed": "err", "down": "err", "standby": "idle"}
```

`gkey` is `"warn"` for two states that `_GLYPH` does not contain:

| `_status_of` returns | intended glyph | actually rendered |
|---|---|---|
| `("activating", "warn")` | ▲ | **○ idle** |
| `("reloading", "warn")` | ▲ | **○ idle** |
| `("running · not-enabled-at-boot", "warn")` | ▲ | **○ idle** |

This contradicts the class docstring, which documents the semantics as
"● running · ▲ activating/not-enabled · ○ standby-idle · ✕ down/failed".

**Second-order effect in `_render_counts`** (`:~380`):

```python
word = self._status_of(idx)[0]
if word == "running":   run += 1
elif word == "standby": standby += 1
else:                   down += 1
```

A service that is **active but disabled-at-boot** produces the composite word
`"running · not-enabled-at-boot"`, which is `!= "running"` — so it is counted
under `down`. The status line reports a running unit as down.

**Fix:** stop packing presentation into the status word. Either use `gkey`:

```python
glyph = STATUS_GLYPH[gkey]
```

and make `_render_counts` test `gkey == "ok"`, or return a separate
`counts_as_running: bool`.

---

## T4-004 — `action_debug_dump` interpolates raw data into markup

| | |
|---|---|
| **Where** | `engines/voice/tui4/app.py`, `action_debug_dump` |
| **Severity** | medium |
| **Status** | open |

```python
log.write(f"[dim]{ev.get('event', '?')} {data[:100]}[/dim]")
```

`#chat-log` is constructed with `markup=True`, and `RichLog.write()` runs
strings through `Text.from_markup()` (verified in textual 8.2.8,
`RichLog.write` → `if self.markup: renderable = Text.from_markup(content)`).

`data` is raw event payload — for `ConfigChanged` that is config text, the
exact source of brackets.

Verified behaviour of `Text.from_markup`:

```
'cfg val=[foo]'    -> 'cfg val='          # content silently eaten
'cfg val=[/dim]'   -> MarkupError: closing tag '[/dim]' ... doesn't match any open tag
```

**Result:**
- Any `[...]` in event data is **silently dropped** from what is advertised as
  a *raw* syslog dump — the feature defeats its own purpose.
- A stray closing tag raises `MarkupError` out of the key binding.

The same applies to the `chat-log` writes elsewhere, but those predate this
range; this call site is new.

**Fix:** write a `Text` object instead of a markup string (bypasses
`from_markup` entirely):

```python
from rich.text import Text
log.write(Text(f"{ev.get('event','?')} {data[:100]}", style="dim"))
```

---

## T4-005 — `flash()` called directly from a worker thread

| | |
|---|---|
| **Where** | `engines/voice/tui4/pages/workers.py`, `_toggle_worker` |
| **Severity** | low |
| **Status** | open — confidence: medium |

`_toggle_worker` is `@work(thread=True)` and calls `self._flash(...)` on both
the error and success paths:

```python
except Exception as e:
    self._flash(f"{unit}: {e}")     # worker thread
    return
time.sleep(1.5)
self.action_refresh()
self._flash(f"{unit} {verb} ✓")     # worker thread
```

`_flash` → `StarlightApp.flash()` → `self.set_timer(6.0, _clear)`, and
`MessagePump.set_timer` mutates `self._timers` (a `set`) and calls
`timer._start()` — neither is documented as callable off the UI thread.

The same file does this correctly in `_journal`:

```python
self.app.call_from_thread(self.query_one("#wd-journal", Static).update, text)
```

and the module's own history calls out this exact class of defect
(`P8.6: sync systemctl on the UI thread froze the app`).

**Fix:**

```python
self.app.call_from_thread(self._flash, f"{unit} {verb} ✓")
```

---

## Also noted (not filed)

- **`action_toggle_selected` / `_toggle_worker` TOCTOU** — the confirm dialog
  captures `verb` on the UI thread, but `_toggle_worker` recomputes
  `idx = self._sel` and `verb` from `self._states[idx]` when the thread starts.
  If the 4 s `_tick` refresh changes the state while the modal is up, the
  confirmed verb can differ from the executed one. Narrow, low impact.
- **`_render_rail` cache key omits `head`** (`pages/chat.py`) — the update is
  gated on `body != self._rail_cached`, but `head` carries `turn_count` and
  `last N`. When `body` is the constant `"(no timed turns yet)"`, the header
  count freezes at its first rendered value.
