<div align="center">

# 🌙 Starlight Engine

### ✨ Moonlight OS — your realtime AI voice + visual companion ✨

*Python engine core 🧠 + npm-modular frontend 🎨 — one repo, one command*

[![Python](https://img.shields.io/badge/Python-3.10+-3776ab?logo=python&logoColor=white)](https://python.org)
[![Node](https://img.shields.io/badge/Node-18+-339933?logo=node.js&logoColor=white)](https://nodejs.org)
[![License](https://img.shields.io/badge/license-Private-ff69b4)](#)
[![Status](https://img.shields.io/badge/status-alive-success)](#)

**🌙 Moonlight** *calm cyan companion* · **💗 Zero Two** *playful magenta energy*

</div>

---

## 🎬 See it live

<div align="center">

| 🖥️ **The HUD** — Jarvis-style holographic frontend (React + three.js) |
|:--:|
| ![HUD live](docs/assets/hud-live.png) |

| 🎭 **Mode tour** — one entity, four materials: `ASCII → WAVE → HOLO → CONSTRUCT` |
|:--:|
| ![Mode tour](docs/assets/cockpit-modes.gif) |

| 💓 **State response** — the entity breathes: `IDLE → LISTENING → THINKING → SPEAKING` |
|:--:|
| ![State tour](docs/assets/cockpit-states.gif) |

| 🎀 **Persona switch** — `moonlight ⇄ zero_two` |
|:--:|
| ![Personas](docs/assets/cockpit-personas.gif) |

</div>

---

## 🚀 Quickstart

```bash
git clone https://github.com/Starlightmii/starlight-engine.git
cd starlight-engine
npm install                    # 📦 all workspaces (packages/*)
npm i -g ./packages/cli        # 🌍 global `starlight` command

starlight up                   # 🌙 engine + HUD, one process group
starlight cockpit              # 🖥️ terminal cockpit
starlight status               # 📊 22-service table
```

> 💡 **Heads up:** the Python core expects the local model stack (TTS/ASR/wake weights — multi-GB, not in git). See [📖 docs/INSTALL.md](docs/INSTALL.md). The HUD degrades gracefully to an `ENGINE OFFLINE` state without it.

---

## 🧩 What's inside

```
🌙 STARLIGHT ENGINE
│
├── 🐍 Python core (stdlib-only, no pip deps)
│   ├── 🧠 EventBus + Toggles + Watchdog      core/
│   ├── 🔌 Engine service :8771 (REST/WS/SSE)  engines/core/
│   ├── 🎤 Voice loop :8760                    engines/voice/
│   │      wake → VAD → ASR → LLM → TTS → speak
│   ├── 🖥️ Cockpit TUI (4 render modes)        engines/voice/cockpit/
│   └── 🎛️ Switchboard CLI (22 services)       cli/switchboard.py
│
└── 📦 npm workspaces (packages/)
    ├── 🎨 @starlight/hud   React 18 + three.js holographic HUD
    └── ⚡ @starlight/cli   zero-dep global launcher (codex-style)
```

| Package | Path | What it is | Install |
|---|---|---|---|
| ⚡ `@starlight/cli` | `packages/cli` | Global launcher — `starlight up/hud/cockpit/status/…` | `npm i -g ./packages/cli` |
| 🎨 `@starlight/hud` | `packages/hud` | Holographic HUD — SSE-driven, read-only vs engine | `npm run hud:dev` |
| 🐍 engine core | `main.py` | Voice runtime + telemetry + watchdog | `starlight up` |
| 🖥️ cockpit | `engines/voice/cockpit/` | Terminal cockpit: 4 modes × 7 states × personas | `starlight cockpit` |

📚 **Deep dives:** [🏗️ Architecture](docs/ARCHITECTURE.md) · [📦 Modules](docs/MODULES.md) · [🔌 API](docs/API.md) · [📖 Install](docs/INSTALL.md) · [⚡ Realtime pipeline](docs/REAL-TIME-PIPELINE.md)

---

## 🎭 Personas

| | 🌙 Moonlight | 💗 Zero Two |
|---|---|---|
| **Vibe** | calm, warm, soft cyan | playful, bold, magenta |
| **Voice** | Qiqi (GPT-SoVITS) | Mi / Hu Tao (GPT-SoVITS) |
| **Launch** | `starlight cockpit` | `starlight cockpit zero_two` |
| **VRAM** | ~1.5 GB FP16 | ~1.3 GB FP16 |

Both voices dual-reside on a single 6GB GPU (~4.3 GB total with ASR). 🎯

---

## 🗺️ Port map

| Port | Service | Emoji |
|---|---|---|
| `:8760` | voice loop (health/stats/events/perf) | 🎤 |
| `:8765` | ASR WebSocket (Nemotron bilingual) | 👂 |
| `:8771` | engine core (REST/WS/SSE) | 🧠 |
| `:9880` | TTS GPT-SoVITS (Qiqi + Mi) | 🗣️ |
| `:20128` | LLM router (OmniRouter) | 🤖 |
| `:4300` | status dashboard | 📊 |
| `:5199` / `:5174` | HUD dev / prod | 🎨 |

---

## 🛠️ Requirements

- 🐍 Python 3.10+ (engine core — stdlib only)
- 🟢 Node 18+ (HUD + CLI)
- 🐧 Linux + systemd user session + PipeWire (built on Arch + Hyprland)
- 🎮 6GB GPU recommended (RTX 3050 class)

## 📜 License

🔒 Private — © Starlight. Not for redistribution.

---

<div align="center">

*made with 💜 by Starlight — the companion that builds herself*

</div>
