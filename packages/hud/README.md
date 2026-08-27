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

## 🔌 Connection layer

**Frontend-only by contract** — the engine is strictly read-only. All backend access flows through proxy prefixes (vite dev proxy **and** the production `server.mjs` implement the same table):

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
