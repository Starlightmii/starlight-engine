# Code Review — `ocr review` × `opencode-zen/space-bunny-free`

- **Date:** 2026-09-29
- **Model:** `opencode-zen/space-bunny-free` (via omniroute)
- **Flags:** `--effort high` first attempt → resumed at `--effort medium`;
  `--concurrency 1 --max-tokens 60000 --max-tools 60`
- **Range:** `a39b321..HEAD`
- **Scope:** `engines/voice/tui4/pages/settings.py` (F5, +1162/-298 — the largest
  change in the range)
- **Result:** 7 findings, 0 items failed, ~4.79M tokens, 1h24m (after resume)
- **Session:** `514565d0…` → resumed as `b9d27f17…`
- **Status:** complete

## Verification

Three of the seven were spot-checked against source and all three are correct:

| # | Check | Result |
|---|-------|--------|
| 1 | `query("#set-row")` vs mount with `classes="set-row"` | confirmed — line 1600/1601 use `#set-row`, line 1610 mounts `classes="set-row", id=f"set-r-{key}"` so the selector matches nothing |
| 6 | `PILLS["llm_mode"]` order vs `run()`'s cycle map | confirmed — `["omni","local","both"]` at :839 vs `{"local":"omni","omni":"both","both":"local"}` at :657 |
| 7 | hyphen stripped from `cur` but not `opts` | confirmed — `cur = …replace("-", " ")` at :1449, `hit_of` does `o.lower()` only |

## What went wrong first (and how it was fixed)

1. **First attempt failed** with `task_done reported FAILED` after 16 min /
   750k tokens — the model itself reported failure rather than emitting findings.
2. **Retry via `--resume`** at `--effort medium` completed cleanly.

Two config traps found on the way, worth remembering:

- **`--max-tokens` must exceed the initial prompt size.** At `30000` the run
  aborted at round 1 with *zero* tool calls, because the settings.py prompt alone
  is ~39.4k tokens (`prompt tokens (39367) exceed 80% of max_tokens(30000)`).
  For big files use `60000`.
- **`--max-tools 40` is silently raised to 50** (`below minimum 50, using 50`).

---

## S1 — `#set-row` ID selectors never match a class-based mount *(bug · medium)*

`settings.py:1600-1602`

```python
self.query("#set-row").remove()
self.query("#set-grp").remove()
```

The widgets are mounted with **classes** `set-row` / `set-grp` and *dynamic* ids
`set-r-<key>` / `set-g-<group>`, so `self.query(...)` always returns an empty
DOMQuery and nothing is ever removed.

Consequences:
1. When the key set changes, the old `Static`s stay mounted and
   `host.mount(*kids)` reuses the same ids → `DuplicateIds`, leaving the list
   half-built with stale rows.
2. `_dead()` mounts the offline chip as a bare `Static(offline_line(why))` with
   no class/id, so after `r` retries succeed that chip is never removed — the
   "engine offline" line stays above the freshly loaded rows.

```diff
- self.query("#set-row").remove()
- self.query("#set-grp").remove()
+ self.query(".set-row").remove()
+ self.query(".set-grp").remove()
+ self.query(".set-dead").remove()   # _dead() should mount classes="set-dead"
```

## S2 — selection list ignores collapsed/filtered rows *(bug · medium)*

`settings.py:1642-1643`

`_sel_keys` is built from **all** actionable rows, ignoring collapsed groups and
the `/` filter, yet `_paint()` immediately hides the filtered-out/collapsed ones
with `add_class("hidden")`. `action_move` / `action_jump_group` walk the
unfiltered list, so the marker can sit on a row that is not rendered:

- collapse the group holding the current selection with `c` → the selected row
  disappears, yet the very next `enter` still fires `run()` on it;
- narrow with `/` → arrows walk into matches-off rows and `enter` toggles an
  invisible setting.

```diff
  self._sel_keys = [r[4] for r in rows
-                           if r[3] in ("toggle", "cycle", "action")]
+                           if r[3] in ("toggle", "cycle", "action")
+                           and not self._is_hidden(r, f)]
```

## S3 — `refresh_rows()` mutates the DOM from a worker thread *(bug · medium)*

`settings.py:1994-1998`

In a `@work(thread=True)` worker this runs `_paint()` off the event loop — and
`_paint()` calls `query_one()`, `mount()` and `Static.update()`. Textual only
allows DOM mutation on the event-loop thread; it can race with the pending
`call_from_thread(self._clear_pending, …)` and produce torn/duplicated widgets
or lost mounts. The same violation exists in the confirm-early-return branch above.

```diff
  self.app.call_from_thread(self._clear_pending, "⚠ preset stopped — …")
- self.refresh_rows()
+ self.app.call_from_thread(self.refresh_rows)
```

*Same class of defect as T4-005 / F4 in `workers.py` — this codebase keeps
reintroducing it.*

## S4 — failed key inside a preset bundle reported as success *(bug · medium)*

`settings.py:1999-2001`

A failed key is silently swallowed: the loop only suppresses the `_applied` mark
for acks starting with `✗`, keeps applying the remaining keys, then
unconditionally flashes `preset <name> applied`.

**Reproduce:** make one of the bundle's POSTs fail (engine up but `/config`
refusing, or a systemctl call timing out) → the bundle is half-applied, yet the
ack reports success and `self._preset` is shown in the rail/header as if fully
active.

```diff
- if isinstance(ack, str) and not ack.startswith("✗"):
-     self._applied[key] = _t.time()
+ if isinstance(ack, str) and ack.startswith("✗"):
+     failed.append(key)
+     continue
+ self._applied[key] = _t.time()
```

Collect failed keys and report the partial result (or abort).

## S5 — swallowed `/tmp` mode-mirror write still reports success *(bug · medium)*

`settings.py:664-666`

The failed `/tmp/starlight_voice_mode` write is swallowed, yet the action still
returns `llm mode → <nxt> ✓`. `_mode()` reads that mirror back for the
"Local-LLM only" row, so when `/tmp` is unwritable (read-only mount, permission,
fd exhaustion) the engine's `/config` change succeeds while the UI keeps
reporting the previous mode and the mirror-consuming runtime paths never learn
about the switch.

```diff
  except OSError:  # noqa: S108 — app-owned, non-secret mode mirror
-     pass
+     return f"llm mode → {nxt} ✓ (mode mirror not written)"
```

## S6 — pill strip advertises a different cycle than `run()` takes *(bug · low)*

`settings.py:839`

The pill strip claims to be "the exact cycle `walk()` each key takes", but
`run()` maps `local→omni`, `omni→both`, `both→local`, i.e. the real order is
**omni → both → local**. With the default `omni` the control advertises `local`
as next while pressing tab/→ actually lands on `both`, and the highlight jumps
two positions.

Same drift one block above: `SLIDERS` caps `wake_moon`/`wake_zt` at `hi=0.60`
while `run()` cycles them with `cyc(val, 0.10, 0.90, 0.05)`, so any configured
value above 0.60 renders as a full bar.

```diff
- "llm_mode": ["omni", "local", "both"],
+ "llm_mode": ["omni", "both", "local"],
```

Derive both vocabularies from the same source as `run()`.

## S7 — hyphen normalization applied to `cur` but not `opts` *(bug · medium)*

`settings.py:1449-1450`

`cur` is normalized by stripping hyphens (`"listen all"`), but `opts` still
carries the hyphenated literals from `_opts()` (`["gated", "listen-all"]`), so
`hit_of()` never matches hyphenated options. For the `wake` row the value really
is `"listen-all"` (see `actions()`), so:

- the compact branch highlights **gated** as current while the actual state is
  `listen-all`, and previews `gated → listen-all` instead of the reverse;
- the full strip renders *both* options as unselected DIM.

```python
cur = self._strip(val).lower().replace("-", " ")
def hit_of(o):
    ol = o.lower()          # ← never strips "-"
```

Fix by normalizing the option list too, so current and next are computed on the
same representation.

---

## Coverage note

Still **not** reviewed by any completed run: `memory.py` (+748), `doctor.py`
(+492), `miclab.py` (+393), `stt.py` (+142), `app.py` (+98), `core.py`,
`engine.py`, `bus.py` (bus partially covered by an earlier qwen run).

Previously completed: `chat.py` + `workers.py` (10 findings — see
`REVIEW-spacebunny-2026-09-29.md`), `bus.py` (2 findings from a qwen run).
