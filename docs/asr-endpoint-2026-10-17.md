# ASR endpointing — how an utterance really ends (step A trace)

Date: 2026-10-17. **This document corrects the step-E measurement, which was
wrong about production.**

## Correction first

Step E reported `last-sample -> final = p50 10,170 ms / p95 10,365 ms`, a 26x
miss against the 400 ms target, and concluded the service had no endpointing.
That conclusion was wrong. My paced harness simply never sent the message the
voice loop actually sends. Re-running the identical harness **with
`input.commit`**:

```
   1/8      42 ms  Open the terminal now.       -> Open the terminal now.
   2/8      34 ms  What time is it?             -> What time is it?
   3/8      34 ms  That is definitely wrong.    -> That is definitely wrong.
   4/8      26 ms  Could you please open the door? -> Could you please open the door?
   5/8      29 ms  The weather will be pleasant this afternoon.
   6/8      64 ms  Set a reminder for seven fifteen. -> Set a reminder for 715.
   7/8     657 ms  I have forty seven unread messages -> I have 47 unread messages.
   8/8     258 ms  Ask Starlight whether the build finished.

  p50 38 ms   p95 258 ms   max 657 ms      target p95 < 400 ms -> PASS
```

10.2 s -> 38 ms p50. The 10 s number was the **fallback timer**, never the
production path. `docs/asr-endpoint-2026-10-17.md` previously said the service
needed silence endpointing; that recommendation is withdrawn.

## The real path, with file:line

### Which component decides the utterance ended

**The client-side FireRed VAD gate**, not the ASR service.

- `engines/voice/service_asr.py:9-13` — "P1-1 VAD gating (2026-10-16): audio is
  sent ONLY while the local FireRedVAD gate is open, with a 300 ms pre-roll ring
  so no speech is clipped. Silence never reaches the service... End-of-turn
  stays owned by main.py: `finish()` sends `input.commit` at the pipeline's
  semantic end-of-speech, and `cancel()` sends `input.clear` for abandoned
  turns."
- The gate is the same omnivad `FireRedVAD` used by the wake path
  (`vad_gate_firered.VADGateFireRed`), so wake and command VAD agree.

So: **FireRed (client) decides; the service is told.**

### What is sent to the ASR on :8780

A JSON control message over the WebSocket, not a special audio frame:

- `engines/voice/service_asr.py:326` — `finish()` calls
  `_trace_mark("input_commit")` then queues `_END`
- `engines/voice/service_asr.py:436` — the send loop emits
  `{"type": "input.commit"}`
- `engines/voice/service_asr.py:441` — abandoned turns emit `{"type": "input.clear"}`
- `engines/voice/service_asr.py:444` — onsets emit `{"type": "input.onset", "offset_ms": ...}`

Server side:

- `engines/asr_service/server.py:490` — `elif ttype == "input.commit":` ->
  `_finish_utterance(ws, session_id, utt, session_samples, "client")`, i.e. an
  **immediate** final
- `engines/asr_service/server.py:497` — `input.clear` -> `ENGINE.cancel(st)` +
  `utterance.cancelled` (the cough / false-wake guard)

The 10 s `no_audio_commit_s` timer (`config.py:74`, used at `server.py:353`) is
only reached when a client never commits — a **backstop for a dead client**,
not the normal exit. My step-E harness was that dead client.

### Which port is really used

- Live `/config` reports `effective_ws = ws://127.0.0.1:8780/v1/asr/stream`
  and `backend = service`.
- `engines/voice/voice_loop.py:34` hardcodes `ASR_WS_URL =
  "ws://127.0.0.1:8765/ws"`, and `voice_loop.py:793` uses
  `cfg["legacy_ws"]` — but that branch only runs when `cfg["backend"] !=
  "service"` (`voice_loop.py:786`). **8765 is not listening** (confirmed via
  `ss -ltnp`: only 8081, 8771, 8760, 8780, 9880), so that constant is dead
  code in production and is a trap for anyone testing it by hand.
- Batch fallback goes over HTTP instead: `voice_loop.py:788`
  `_transcribe_service_http(cfg["service_http"], ...)` to `:8780`.

## Answering the standing question

The real path does **not** show a missing endpoint signal. Nothing needs
fixing in `asr_service`, and **no second VAD should be added there** — the
client already owns endpointing precisely so the GPU stays idle while the user
is quiet. The earlier "add silence endpointing to the service" recommendation
was based on the bad measurement and is withdrawn.

What is genuinely worth cleaning up later: `voice_loop.py:34`'s dead
`ASR_WS_URL` constant pointing at a port that does not exist.
