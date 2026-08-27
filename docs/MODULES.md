# 📦 Modules

Starlight Engine is an **npm workspaces monorepo**. Every installable piece lives in `packages/` and follows the codex/claude-code pattern: a `package.json` with a `bin`, zero or minimal deps, global-installable.

```bash
npm install                 # 📦 all workspaces
npm i -g ./packages/cli     # 🌍 → global `starlight` command
```

---

## ⚡ @starlight/cli — `packages/cli`

The single entry point. Zero npm dependencies (Node stdlib only).

```bash
starlight up          # 🌙 engine + HUD as one process group (SIGINT cleans both)
starlight hud         # 🎨 HUD only (vite dev :5199)
starlight cockpit     # 🖥️ terminal cockpit [moonlight|zero_two]
starlight status      # 📊 22-service status table
starlight health      # 🩺 TTS/ASR/LLM/voice-loop telemetry
starlight <cmd>       # 🔀 anything else → Python switchboard
                      # (start/stop/restart/logs/fix/watch/tts-say/mic/…)
```

`starlight up` prefers the built HUD (`packages/hud/dist` + zero-dep static server on :5174) and falls back to vite dev (:5199) when no build exists. It **probes ports first** — already-running services are reused, never double-spawned.

🔧 Env: `STARLIGHT_PYTHON` overrides the interpreter (default `python3`).

---

## 🎨 @starlight/hud — `packages/hud`

Jarvis/Ultron-DNA holographic companion HUD. React 18 + TypeScript + three.js + @react-three/fiber + zustand. **Frontend-only by contract** — never touches engine code; all access via proxy prefixes:

| Prefix | Target | Purpose |
|---|---|---|
| `/engine` 🧠 | :8771 | SSE primary (`/engine/events`), ws:true |
| `/tts` 🗣️ | :9880 | GPT-SoVITS |
| `/fast` ⚡ | :9881 | kokoro-fast-tts |
| `/asr` 👂 | :8765 | WebSocket ASR |
| `/router` 🤖 | :20128 | LLM router reachability |
| `/loop` 🎤 | :8760 | voice-loop HTTP (POST /chat) |

```bash
npm run dev --workspace=@starlight/hud     # 🔥 :5199 live reload
npm run build --workspace=@starlight/hud   # 🏗️ typecheck + dist/
npm run serve --workspace=@starlight/hud   # 🖼️ zero-dep static server :5174 (with engine proxy!)
```

🧬 **Key internals:** `src/net/connections.ts` (SSE + backoff + tolerant event parser) · `src/store/holo.ts` (zustand state) · `src/hud/*` (panels: pipeline lane, conversation, emotion, flight recorder, command palette…) · `src/three/*` (hologram core) · `src/ascii/*` (ASCII avatar mode)

---

## 🐍 engine core — Python (not an npm package)

The runtime the modules talk to. Stdlib-only Python; no pip requirements for the core loop.

| Path | Role |
|---|---|
| `main.py` 🚀 | boot sequence: config → EventBus → toggles → watchdog → engine :8771 |
| `core/` 🧠 | event_bus, toggles, watchdog |
| `engines/core/` 🔌 | :8771 REST/WS/SSE service + voice-loop event bridge |
| `engines/voice/` 🎤 | voice loop :8760, wake, VAD, cockpit, tui |
| `engines/asr` `engines/tts` `engines/llm` 🤖 | model adapters |
| `cli/switchboard.py` 🎛️ | 22-service management CLI |
| `config/master.yaml` 🎚️ | toggles + providers |

---

## 🖥️ cockpit — `engines/voice/cockpit/`

Terminal-native realtime AI cockpit (pure stdlib curses).

```bash
starlight cockpit [moonlight|zero_two]
```

- 🎭 **MODE** `ASCII | WAVE | HOLO | CONSTRUCT` — renderer only; one shared Scene→Field→Renderer pipeline
- 💓 **STATE** `IDLE | LISTENING | THINKING | SPEAKING | BUILDING | ERROR | PAUSED` — entity visibly breathes/shakes per state
- 🎀 **PERSONA** `MOONLIGHT | ZERO_TWO | NONE` · ⚙️ **QUALITY** `AUTO | LOW | MED | HIGH | ULTRA` governor
- ⌨️ Commands: `/mode /persona /scene /quality /state /freeze /health /gpu /logs /debug /construct` · F12 debug overlay · Tab/Enter/Esc focus
- 📐 Layout: responsive 24/52/24 grid, 80x24 → 200x60, input never overlays the visual
