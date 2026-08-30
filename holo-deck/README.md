# HOLO-DECK

Read-only holographic frontend client for the **Starlight engine** (`:8771`).
It OBSERVES the engine over SSE + GET and renders it beautifully. **Zero engine
changes, zero write endpoints** — another agent owns the engine.

```
npm install
npm run dev        # → http://127.0.0.1:5177
```

## Modes

| Key | Mode | What |
|-----|------|------|
| — | **HOLO** (default) | 2400-particle core (single Points draw call), 3 tilted dotted rings, radial waveform (speaking envelope), mic ripples (wake RMS), wake flash, persona crossfade, red shockwave on interrupt |
| `A` | **ASCII** | `<pre>` avatar — mouth frames from the envelope, blink cycle, mic-reactive aura |
| `V` | back to HOLO | manual override always wins |

**Auto-switch**: sustained (3s+) FPS<24 or GPU>85% flips to ASCII with a toast;
recovers when healthy. Manual keys reset the auto streak — your choice wins.

## Panels

- **Vitals** — GPU util / temp / VRAM (from `/resources`, 1s)
- **Mic** — RMS + gain (from `/debug/wake`, 200ms)
- **Events** — live SSE ticker (cap 60)
- **Transcript** — ASR partials → final + her streamed response
- **Latency** — last / p95 / turns (from `/timeline`, 2s)
- **Nameplate** — persona + state + SSE dot

## Engine contract (read-only)

| Source | Rate | Use |
|--------|------|-----|
| `EventSource /engine/events` | live | primary stream (WakeDetected, ASR*, LLM*, TTS*, UserInterrupted, VoiceLoopComplete …) |
| `GET /engine/health` | 5s | online truth |
| `GET /engine/resources` | 1s | vitals |
| `GET /engine/debug/wake` | 200ms | mic RMS |
| `GET /engine/timeline` | 2s | turns + latency |
| `GET /engine/voice`, `/engine/capabilities` | boot | informational |

Missing signals are **derived client-side**: speaking = TTSStarted→TTSFinished
window; mouth = synthetic envelope from sentence length (30Hz); listening =
SpeechDetected→ASRCompleted.

## Dev

- `?mock=1` — hermetic event generator (no engine needed)
- `?gpu=92` — pin GPU util (demo the auto-switch)
- Dev/test bridge: `window.__holoAppStore` (the app's zustand instance —
  evaluate()-imports can double-instantiate in Vite dev; assert on DOM)

## Perf guards

dpr cap 1.5 · no postprocessing (additive sprites) · single Points draw call
for the core · ASCII mode unmounts the 3D scene entirely · renders pause when
`document.hidden` · no per-frame allocations (attribute/uniform writes only).

## Stack

Vite · React 18 · TypeScript · three.js · zustand. Proxy `/engine → :8771`
in `vite.config.ts`. Fonts: Rajdhani + Share Tech Mono.
