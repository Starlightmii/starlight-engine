# HOLO-DECK 🌙

JARVIS-class holographic UI for the **Moonlight voice runtime**. Iron-Man / Ultron
style interface that visualizes the live voice pipeline — wake detection, ASR,
LLM, TTS — in real time.

**Consumes the existing engine at `:8771`. Additive only — zero changes to
voice-pipeline behavior or latency.**

## Stack

Vite + React + TypeScript + three.js (@react-three/fiber, @react-three/drei) + zustand.
No postprocessing bloom — glow is faked with additive blending + CSS.

## Run

```bash
# dev (hot reload)
npm run dev            # http://127.0.0.1:5173

# production
npm run build
node server.mjs        # static build on http://127.0.0.1:5174
# or: systemctl --user start starlight-holo.service
```

## Architecture

```
engine :8771 ──WS /ws──▶ engineSocket.ts ──▶ zustand store ──▶ scene + HUD
             └─SSE /events (fallback)          ▲
REST pollers: /resources 1s · /debug/wake 200ms · /timeline 2s · /status 5s · /toggles 10s · /capabilities 30s
```

### Engine contract (additions, all additive §2.3)

| Addition | What |
|---|---|
| `audio_level` event | ~20Hz playback RMS while TTS plays (PipeWire monitor tap) |
| `avatar_state` event | ~10Hz {persona, mode, emotion, mouth, blink} derived from all bus events |
| `POST/GET /toggles` | master.yaml hot toggles (plain keys → `toggles.*`, `providers.llm` → LLM mode) |
| CORS | `127.0.0.1` / `localhost` origins only — foreign origins get nothing |
| `/resources` `/timeline` `/capabilities` `/memory/search` | UI data endpoints |
| WS `stop_tts` / `force_persona` | UI commands (barge-in path, persona swap) |

### Scene (≤12 draw calls, dpr ≤ 1.5)

- **Core** — icosahedron sphere, fresnel rim + noise displacement shader, breathes at idle, pulses with `audio_level`
- **Rings** — 3 line-rings, speed by mode: idle .2 / listening .6 / thinking 1.6 / talking 1.0
- **WaveformRing** — 96 instanced bars from 64-sample audio history, alive only while talking
- **MicRipples** — expanding rings from bottom emitter while listening, rate ∝ mic RMS
- **Shockwave** — red ring + camera jolt on `UserInterrupted`
- **ParticleField** — 1500 stars, 1 draw call · **HexGrid** — faint cyan floor

### Personas

| | moonlight | zero_two |
|---|---|---|
| primary | `#C4B5FD` | `#F472B6` |
| secondary | `#8B5CF6` | `#EC4899` |
| motion | slow, 0.2Hz breathing | snappy, 1.25× speed |

Theme crossfade < 300ms on `WakeDetected` (CSS vars + shader color lerp).

### UI modes — keys `V` / `A` / `D`

- **HOLO** — full 3D scene
- **ASCII** — zero-GPU retro avatar (46×22 char face per persona, mouth/blink/brows from `avatar_state`)
- **DEBUG** — raw store dump overlay

Auto-switch: GPU util > 85% for 10s **or** `ResourceModeChanged{mode:gaming}` →
ASCII; recovers to HOLO after 5s below 70%.

## GPU budget

Target: < 3% GPU util, < 150MB VRAM while open. Guardrails: dpr cap 1.5, no
shadows, no bloom pass, additive sprites for glow, low-power GL context.

## Layout

```
┌──────────────── TopBar (OS · clock · MODE · nameplate) ────────────────┐
│ VitalsPanel │                                        │ TranscriptPanel │
│ WakeMeter   │            3D HOLO CANVAS              │ EventTicker     │
│             │                                        │ LatencyPanel    │
├──────────────── ControlsBar (LLM · STOP · persona · UI mode) ──────────┤
```
