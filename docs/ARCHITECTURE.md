# 🏗️ Architecture

## 🤝 The two halves, merged

**🐍 Backend (Python)** — `main.py` boots the engine core:

1. 🎚️ `core/toggles.py` — `config/master.yaml` hot-reloadable feature toggles
2. 🧠 `core/event_bus.py` — asyncio pub/sub, the nervous system; every engine event flows through it
3. 🐕 `core/watchdog.py` — pings systemd services every 5s, auto-restarts after 3 failures
4. 🔌 `engines/core/engine.py` — the :8771 service: REST + WebSocket + **SSE `/events`**, plus a bridge that re-emits real voice-loop events (:8760) onto the bus
5. 🎤 `engines/voice/` — the voice loop (:8760): wake word → VAD → ASR (ws :8765) → LLM (router :20128) → TTS (:9880) → speak
6. 🖥️ `engines/voice/cockpit/` — terminal cockpit renderer stack
7. 🎛️ `cli/switchboard.py` — 22-service management CLI

**📦 Frontend (npm)** — `packages/`:

- 🎨 `@starlight/hud` — the holographic HUD. **Strictly read-only against the engine**: all backend access goes through the Vite dev proxy (`/engine` → :8771, `/tts` → :9880, `/asr` → :8765, `/router` → :20128, `/loop` → :8760). Primary data channel is SSE `EventSource('/engine/events')` with exponential-backoff reconnect; REST polls at 1–5 Hz for resources/health. On total event loss (>8s) it dims to an `ENGINE OFFLINE` overlay, preserving last state.
- ⚡ `@starlight/cli` — the npm launcher. Spawns the Python engine and the HUD as one process group, cleans up on SIGINT/SIGTERM.

## 🌊 Data flow

```
🎤 mic → 👂 wake(:8765) → VAD → ASR(:8765 ws) → 🤖 LLM(:20128) → 🗣️ TTS(:9880) → 🔊 speakers
                    │
                    ▼  events
        voice loop :8760 /events ──bridge──► engine :8771 /events (SSE)
                                                  │
                              ┌───────────────────┼──────────────────┐
                              ▼                   ▼                  ▼
                        🎨 @starlight/hud   🖥️ cockpit (curses)  📊 dashboard :4300
```

## 🖥️ Cockpit render stack

One shared pipeline, four materials — mode switching changes visualization, never the object:

```
Scene → Entity/Persona → Visual Field (coherent noise) → Renderer → Frame diff → Terminal
```

- 🎭 **MODE** = renderer only: `ASCII | WAVE | HOLO | CONSTRUCT`
- 💓 **STATE** = `IDLE | LISTENING | THINKING | SPEAKING | BUILDING | ERROR | PAUSED` — drives radial scale/rim jitter so the entity visibly breathes
- 🌌 **SCENE / PERSONA / QUALITY** are independent axes; AUTO quality governor degrades effects under frame-time pressure before identity
- 🧹 Dirty-region rendering: only changed cells are written; empty cells are erased (no ghost glyphs across mode switches)

## 🔌 Port map

| Port | Service |
|---|---|
| `:8760` 🎤 | voice loop HTTP (health/stats/events/perf/sysmon, POST /chat) |
| `:8765` 👂 | ASR WebSocket (Nemotron 0.6B bilingual) |
| `:8766` 🛠️ | ASR admin HTTP |
| `:8771` 🧠 | engine core (REST/WS/SSE) |
| `:9880` 🗣️ | TTS GPT-SoVITS (Qiqi + Mi, FP16) |
| `:9881` ⚡ | kokoro-fast-tts (optional) |
| `:20128` 🤖 | LLM router (OmniRouter) |
| `:4300` 📊 | status dashboard |
| `:5199` 🎨 | HUD vite dev |
| `:5174` 🖼️ | HUD static prod server |

## 📦 Model assets (not in git)

Weights live outside the repo and are symlinked at setup time — see `MANIFEST.md`:

- 🌙 `engines/tts/qiqi_tts` → `~/.hermes/moonlight-tts/qiqi_tts` (~5.4 GB)
- 💗 `engines/tts/mi_tts` → `~/.hermes/moonlight-tts/mi_tts`
- 👂 wake models + biometrics → Data Storage disk
- ☁️ **Cloud backup:** both voices mirrored privately on HuggingFace → `pankajis95/moonlight-tts-qiqi` / `moonlight-tts-mi`

`.gitignore` blocks `*.pth/*.bin/*.onnx/*.safetensors/*.gguf` globally — the repo is code-only by design. 🔒
