# 🎨 @starlight/hud

> ✨ **Jarvis-style holographic companion HUD** for the Moonlight voice engine.
> React 18 + TypeScript + three.js + @react-three/fiber + zustand.

![HUD live](../../docs/assets/hud-live.png)

## 🚀 Run

```bash
npm run dev      # 🔥 http://127.0.0.1:5199 (vite dev + proxy)
npm run build    # 🏗️ typecheck + production bundle
npm run serve    # 🖼️ zero-dep static server :5174 WITH engine proxy
```

## Mission Control

The default browser entry is a lightweight, responsive console. It does not need
WebGL, external fonts, or a paid browser API. The **Hologram** link preserves the
original 3D HUD at `?view=holo`; the legacy `?simulate=1` test mode remains separate.

- Choose Moonlight or Zero Two for the next real typed turn. Speak replies is off by
  default. Turning it on requests the existing local TTS pipeline; no model settings
  or weights are changed.
- Activity, model, tool counts, desktop readiness, and pending review totals come
  from the local services, not simulated data. When disconnected the UI keeps the
  last snapshot; it blocks new sends and never replays a failed request.
- Local review is read-only. Inspect command proposals in your own terminal with
  `starlight desktop pending`. Open- and focus-style desktop tools still follow the
  engine's own authorization rules.
- The voice registry tile reports installed and loaded voices; it does not import,
  train, or change voices.

### Browser verification

```bash
cd packages/hud
npm run build
node verify_mission.cjs                 # Chromium against deterministic fixtures
node verify_mission.cjs --live          # Read-only live telemetry through production proxy
node verify_mission.cjs --live-chat     # Live telemetry + a silent, read-only greeting
```

The verifier starts a temporary loopback HTTP server and cleans it up; it doesn't
restart any running engine. Set `CHROMIUM_PATH` to a local browser executable if
the system Chromium isn't in `/usr/bin/chromium`. If no system browser exists,
use `npx playwright install chromium`.

## 🔌 Connection layer

**No new backend endpoints.** The HUD observes existing telemetry and submits typed chat through the existing voice-loop endpoint. All backend access flows through proxy prefixes (vite dev proxy **and** the production `server.mjs` implement the same table):

| Prefix | Target | Purpose |
|---|---|---|
| `/engine` 🧠 | :8771 | SSE primary (`/engine/events`), ws:true |
| `/tts` 🗣️ | :9880 | GPT-SoVITS |
| `/fast` ⚡ | :9881 | kokoro-fast-tts |
| `/asr` 👂 | :8765 | WebSocket ASR |
| `/router` 🤖 | :20128 | LLM router reachability |
| `/loop` 🎤 | :8760 | voice-loop HTTP (POST /chat) |

📡 **Events:** PRIMARY = SSE `EventSource('/engine/events')`, exponential-backoff reconnect (1s→30s). On total loss (>8s silent) → **ENGINE OFFLINE** hologram-dim overlay, last state preserved.

🧬 **Tolerant parser:** case-insensitive event names; unknown events land in the ticker only.

## 🗂️ Structure

```
src/
├── net/connections.ts   📡 SSE + backoff + REST pollers
├── store/holo.ts        🧠 zustand state (vitals, turns, services)
├── hud/                 🖼️ panels: pipeline lane, conversation, emotion,
│                        flight recorder, command palette, toasts…
├── three/               🌌 hologram core, rings, particles, backdrop
├── ascii/               🔤 ASCII avatar mode
└── wave/                🌊 wave persona visual
```

## 🎭 Personas

🌙 **Moonlight** — calm cyan · 💗 **Zero Two** — playful magenta
