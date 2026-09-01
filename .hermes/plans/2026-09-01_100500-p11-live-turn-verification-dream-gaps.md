# P11 — Live Wake-Word Turn Verification + DREAM Gap Audit

Date: 2026-09-01 · Follows: P10 (`3a9a18b`, SSE vocabulary closed, 27/27) ·
Status: PLAN — not started

## Goal

Two things left open at the end of P10:

1. **Turn events were never proven LIVE.** The 5 new store cases
   (CommandReady, ASRTimeout, TurnComplete, ToggleChanged, ASRHealthMiss)
   passed only via unit injection. No live turn has flowed since they
   shipped — engine has been idle, and the real mic path was mid-overhaul.
2. **DREAM.md promises have never been audited against the build.** The
   vision doc is the canonical contract ("every feature must serve this
   document") but there is no shipped/partial/missing accounting.

P11 closes #1 completely and turns #2 into a concrete, evidence-backed
gap table with the small frontend gaps fixed inline.

## Current context / assumptions

- Engine core :8771 up (systemd, `starlight-engine.service`), uptime 8h+,
  CORS already open to 127.0.0.1 origins (engine.py:816 — HOLO-DECK
  ADDITION (d)).
- **`POST /turn` exists engine-side** (engine.py:196-211,
  `handle_synthetic_wake`): publishes WakeDetected → SpeakerVerified →
  ASRCompleted → LLMStarted → TTSStarted → TTSFinished → TurnComplete
  directly onto the bus. This is a REAL SSE flow with synthetic content —
  the perfect live proof that needs no mic and no engine change.
- Voice-loop events (CommandReady, ASRTimeout, ASRHealthMiss,
  VoiceLoopComplete) reach :8771 SSE only via the core's 2Hz bridge of
  :8760/events (engine.py:516). They need a real voice session.
- Mic-VAD overhaul is an ENGINE-SIDE workstream in flight
  (engines/voice/*.py modified, uncommitted — another agent owns it).
  P11 must not touch engines/; findings there get reported, not fixed.
- holo-deck dev server :5177 running; verify suite
  `holo-deck/scripts/verify_p9.mjs` at 27/27.

## Proposed approach

### P11a — synthetic live turn (POST /turn) through the real UI

Extend `verify_p9.mjs` with a live-turn stage (after the P10 unit block):

1. Open a fresh page against the live engine (not mock), settle 5s.
2. From inside the page, `fetch('/engine/turn', {method:'POST', body:
   JSON.stringify({persona:'moonlight', text:'live gauntlet turn'})})`
   (POST is engine-provided; the holo-deck codebase itself stays read-only —
   this is a test-only write, same as the engine's own test tooling).
3. Assert on the store after 2s:
   - `transcript === 'live gauntlet turn'` (ASRCompleted landed)
   - final state: `listening/thinking/speaking === false` (TurnComplete
     closed the window — live proof of the P10 fallback case)
   - `activity` contains "you · live gauntlet turn"
   - `turns` unchanged OR +1 only if a stray VLC arrives (synthetic turn
     publishes no VoiceLoopComplete — assert latency turns count is stable)
   - `sseOpen === true` throughout (no reconnect thrash)
4. Also assert ordering was visible: keep a probe on `lifeState` via a
   60Hz sampler started before POST, assert the sampler saw at least
   THINKING or SPEAKING at some sample (frames are fast — engine publishes
   back-to-back, so allow "only final IDLE" as pass-with-note, not fail).

Checks added: ~4 (transcript, closed-window, activity, no-reconnect).

### P11b — real wake-word mic turn (with the user)

Coordinated live session (user speaks; script only observes):

1. New script `scripts/verify_turn_live.mjs` (or a `--turn` mode on the
   gauntlet) that tails for 60s:
   - `:8771/events` SSE (names + first payload of each)
   - `:8760/events` (voice-loop origin names — CommandReady etc.)
   - `/debug/wake` rms/gain samples (10Hz) for a timeline of mic activity
2. User says: "Moonlight. What's the weather in Jaipur?" (or any phrase).
3. Script asserts on captured data:
   - WakeDetected + persona on :8771 within N seconds of speech onset
   - CommandReady present on :8760 AND forwarded to :8771 (bridge proof)
   - ASRCompleted transcript matches the phrase (spot-check)
   - TTSStarted → audio_level frames @~20Hz during playback → VoiceLoopComplete
   - Full observed vocabulary diff vs `/capabilities` list → the P10 table
     confirmed or amended (expect: CommandReady/ASRHealthMiss visible;
     ASRTimeout only on stall; dead three stay absent)
4. Same assertions against the open browser store (transcript, activity,
   mouth > 0 during TTS, lifeState walk, turn latency recorded in ms).
5. If the wake never fires (VAD gate too strict under the 18k RMS ambient
   noise floor), that is an ENGINE finding → written into the plan's
   findings section for the engine workstream, NOT a frontend failure.
   The script reports rms + score telemetry to make that diagnosis easy.

Checks added: ~6 (wake seen, command bridged, transcript, audio_level
live, VLC ms, store turn record).

### P11c — DREAM gap audit (section walk → table → small fixes)

Walk DREAM.md's 10 sections against the codebase with greps + runtime
probes; produce `phase-11` findings with file evidence:

| DREAM section | Evidence to check | Known status |
|---|---|---|
| THE ROOM | scene.tsx breathing, rings, star field | shipped (P7/P8) |
| THE WAKE | wake flash, persona snap, nameplate | shipped |
| TWO UNIVERSES | binary galaxies, shared-memory bridge | shipped (scene.tsx:31, 330) |
| SHAPE OF A MIND | 4 shapes, LifeState auto-bias | shipped — verify WAVE is shape 3 |
| MEMORY GRAPH | recall pulse journey, candidates, lit path | shipped (mindgraph.tsx:408-483) |
| SECOND BRAIN | regions glow when agents work | **PARTIAL** — lore nodes + recall exist; agent-work → cluster-brightness wiring not found |
| THE CONDUCTOR | gestures + "hand as skeleton of light" pip | PARTIAL? — gestures shipped (P8d); pip shows raw webcam? check pip.tsx for skeleton overlay |
| LIVING STATES | IDLE→…→SLEEP/WAKE | shipped (P7b) |
| EMOTION | 6-axis physics (energy/warmth/humor/…) | shipped (scene uniforms) |
| THE VOICE | universe pulses with her voice | shipped (audio_level @20Hz, P9) |
| PROMISES | recognizable, never a monster, form swaps | shipped |

Fix inline (frontend-only, small): at most 1-2 of the PARTIALs —
likely candidates: gesture skeleton overlay on the pip (draw MediaPipe
landmarks over the mirrored video — the data is already in gesture.ts),
agent-cluster brightness hook (subscribe to agent task events → pulse the
agents cluster heat). Anything bigger → P12 plan entries with scope.

### Order

P11a (self-contained, no user) → P11c audit walk (no user) → write
findings → P11b live mic session (needs the user awake + engine quiet) →
commit + push + wiki phase-11 note.

## Files likely to change

- `holo-deck/scripts/verify_p9.mjs` — + P11a stage (~35 lines)
- `holo-deck/scripts/gauntlet_p9.mjs` — maybe a `--turn` observe mode (~60 lines) or new `verify_turn_live.mjs`
- `holo-deck/src/pip.tsx` — skeleton overlay (IF audit confirms partial + chosen)
- `holo-deck/src/mindgraph.tsx` — agent-brightness hook (IF chosen)
- `.hermes/plans/…p11…md` — this file + findings appended
- Wiki `phase-11-*.md` — final log
- NO engines/ changes. No new store cases expected (vocabulary is closed).

## Tests / validation

- `npx tsc -p tsconfig.json --noEmit` clean after any src change.
- `node scripts/verify_p9.mjs` → target ~35/35 green (27 + P11a ~4 + P11b ~6 — P11b checks recorded from the live session, suite stays green without them if no turn fired).
- Manual: user witnesses one real turn in the browser at :5177.
- Gauntlet vocabulary diff table refreshed with the live-turn data.

## Risks, tradeoffs, open questions

- **Synthetic turn speed**: /turn publishes 7 events back-to-back; the UI
  may not render intermediate states. Mitigation: assert final state +
  activity log (stable), treat intermediate chips as best-effort.
- **Mic-VAD workstream collision**: the engine voice path may be restarted
  mid-session by the other agent. Mitigation: P11b is a single bounded
  session; if the engine restarts, retry once, then report timing.
- **Ambient noise** (~18k RMS noted in profile): wake threshold misses are
  an engine tuning finding — the script captures scores/thresholds to file
  the exact numbers.
- **POST /turn from the test page**: it's a test-only write against an
  engine-provided test endpoint; the app code stays read-only. If this
  offends the "zero writes" rule, run the POST from the script via http
  instead of page fetch (same effect — decide at implementation).
- Open: is the WebcamPip already overlaying landmarks? (grep suggests raw
  video — confirm during audit before planning the overlay fix.)
- Open: does a WAVE shape exist as shapeLock 3? (keys 1-4 exist; confirm
  which shapes.)

## Timeframe

P11a + audit: one session. P11b: 10 minutes with the user, scheduled
when the engine stack is quiet.
