# P10 Scope — Close the SSE Vocabulary (turn-scoped events)

Date: 2026-09-01 · Status: scoped, not started · Follows: P9 (aa3094e + 18a492f)

## Finding

P9 gauntlet verdict after the parser fix: idle vocabulary is 100% covered.
Remaining gap = 7 events the engine DECLARES (capabilities) but the
holo-deck store does not ingest. All are turn-scoped or ops-scoped:

| Event | Source | Payload | When it fires |
|---|---|---|---|
| CommandReady | voice/main.py:558 log_event | duration, samples | silence detected → command batched |
| ASRTimeout | voice/main.py:357 log_event | speech_s, had_partial | ASR partial stall 5s |
| TurnComplete | engine.py:210,290 bus.publish | turn_id | end of every turn |
| ToggleChanged | engine.py:572 bus.publish | key, value | /toggles POST (rare) |

CONFIRMED DEAD (declared in capabilities, published nowhere —
grep for publish/log_event returns zero):
AckPlaying, ResourceModeChanged, EngineLoaded → do NOT wire UI cases;
they are dead vocabulary. Note for engine owner: prune or implement.

Key plumbing fact: voice-loop events (CommandReady, ASRTimeout) reach the
:8771 SSE bus via the core's 2Hz bridge (`bridge_voice_events`, engine.py:516)
which forwards any NEW event by name — so no engine change needed; the UI
just needs store cases.

Also seen in /timeline but undeclared: ASRHealthMiss (watchdog) — worth an
activity-line case too (health blip).

## UI plan (store cases, no engine changes)

1. `commandready` → activity line "command batched (X.Xs audio)" + brief
   LISTENING→THINKING nudge so the state chip doesn't idle between
   speech-end and ASR result.
2. `asrtimeout` → activity line + orange state tint 3s ("restarting ASR").
3. `turncomplete` → drives turn counter + closes the TURN latency bar
   window if VoiceLoopComplete was missed (resilience fallback).
4. `togglechanged` → activity line "toggle KEY = VALUE" (key/value shown).
5. ~~AckPlaying/ResourceModeChanged/EngineLoaded~~ — CONFIRMED DEAD vocabulary
   (published nowhere). No UI cases. Engine owner should prune capabilities.
6. `asrhealthmiss` → activity line (via bridge).

## Verify

- gauntlet_p9.mjs verdict line must read full coverage after cases exist
- verify_p9.mjs: add live-frame unit injections for each new case (shape
  from the payload table above)
- a live wake-word turn against the real engine to see CommandReady +
  TurnComplete actually flow (engine currently idle = only avatar_state)

## Out of scope (engine-owned, separate workstream)

- engines/voice/*.py mic-VAD overhaul in flight (uncommitted working tree)
