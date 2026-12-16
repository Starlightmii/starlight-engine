# Code Review — `ocr review` × `openrouter/qwen/qwen3.8-27b:free`

- **Date:** 2026-09-29
- **Model:** `openrouter/qwen/qwen3.8-27b:free` (via omniroute)
- **Flags:** `--effort medium --concurrency 1 --max-tokens 30000 --max-tools 40`
- **Range:** `a39b321..HEAD`
- **Scope:** `engines/voice/tui4/bus.py` (+63/-0), `pages/stt.py` (+142/-14)
- **Result:** 2 findings on `bus.py`; `stt.py` **failed** (provider 502)
- **Session:** `5e9db629…`, ~1.0M tokens, 1h14m

> This is the only batch where `qwen3.8-27b:free` completed anything. Every other
> qwen batch produced zero findings — see the run-history table at the bottom of
> `REVIEW-spacebunny-2026-09-29.md`.

## Verification

Both findings spot-checked against source — **both correct**:

| # | Check | Result |
|---|-------|--------|
| B1 | does `handle_memory_recent` read `?limit=`? | confirmed — handler ends with `entries = entries[-10:][::-1]`, no query-string read anywhere in the body |
| B2 | is the port hardcoded while `ENGINE_PORT` is overridable? | confirmed — `BUS = "http://127.0.0.1:8771"` at `bus.py:28` vs `ENGINE_PORT = int(os.environ.get("ENGINE_PORT", "8771"))` at `engine.py:39` |

---

## B1 — `limit` parameter is a no-op *(bug · medium)*

`engines/voice/tui4/bus.py:39-40`

```python
def recent(limit: int = 12) -> dict:
    return _get(f"/memory/recent?limit={limit}", BUS)
```

The server-side handler (`engines/core/engine.py` `handle_memory_recent`) never
reads the query string — it always returns `entries[-10:][::-1]`, i.e. at most
10 entries, newest first:

```python
entries = entries[-10:][::-1]  # newest first, last 10
return web.json_response({"entries": entries, "count": len(entries)})
```

Consequences:
- `recent(limit=50)` silently under-delivers (always ≤10);
- `recent(limit=5)` does **not** shrink the response;
- the default of `12` already exceeds the server's cap of `10`.

**Fix:** either drop the parameter (it has no effect on this endpoint) or make
the server honor `?limit=`.

## B2 — hardcoded port desyncs from `ENGINE_PORT` override *(maintainability · low)*

`engines/voice/tui4/bus.py:28`

```python
BUS = "http://127.0.0.1:8771"
```

The engine honors an `ENGINE_PORT` env override
(`engine.py:39`: `ENGINE_PORT = int(os.environ.get("ENGINE_PORT", "8771"))`, and
`discovery_beacon.py` advertises it dynamically). If the operator changes
`ENGINE_PORT`, the beacon and engine move to the new port while this bus keeps
hitting the stale hardcoded `8771` — all three read-only routes then fail with
`EngineOffline`.

**Fix:** derive the base URL from the same source the engine uses (env var or
discovery beacon) instead of a literal.

---

## Failed in this batch

`engines/voice/tui4/pages/stt.py` — never reviewed. Every request failed with

```
provider error (HTTP 502) → EAI_AGAIN: getaddrinfo EAI_AGAIN openrouter.ai
```

i.e. a transient DNS resolution failure for `openrouter.ai`, not a model or
config problem. Retried 6× on both the planning and core-review requests before
giving up. **`stt.py` remains unreviewed.**
