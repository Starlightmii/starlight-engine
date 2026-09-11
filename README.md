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
| `:8765` | ASR WebSocket (Parakeet-Unified EN) | 👂 |
| `:8771` | engine core (REST/WS/SSE) | 🧠 |
| `:9880` | TTS **GPT-SoVITS** — primary (Qiqi + Mi trained voices) | 🗣️ |
| `:9881` | TTS **Pocket TTS persona adapter** — CPU fallback (persona-aware) | 🔋 |
| `:9890` | TTS **Pocket TTS** engine (kyutai 100M, quantized, CPU-only) | 🎧 |
| `:20128` | LLM router (OmniRouter) | 🤖 |
| `:4300` | status dashboard | 📊 |
| `:5199` / `:5174` | HUD dev / prod | 🎨 |

### 🎭 Persona system

Three personas, one registry (`~/.hermes/moonlight-tts/voices.yaml` + `engines/voice/persona.py`):

| Persona | GPT-SoVITS (:9880) | Pocket fallback (:9881) |
|---|---|---|
| **Moonlight** | Qiqi (trained ckpt) | Qiqi clone |
| **Mi** | Hu Tao (trained ckpt) | built-in `lola` |
| **Zero Two** | borrows Mi engine (placeholder) | real Zero Two clone |

Each persona carries its own LLM system prompt, emotion vocabulary, and fast-reply banks.
Wake models exist for Moonlight + Zero Two (`moonlight_v2`, `zero_two_v1`); a Mi wakeword model is future work.
If the GPU engine dies, the voice loop transparently falls back to Pocket TTS on CPU — same personas, zero code changes.
**Worker delegation:** personas can hand individual lines to their staff — a reply line
starting with `[voice: javert]` is spoken in that worker's Pocket voice (max 2/reply).
Direct voice command: *"have cosette say good night"*. All 26 workers + roles: see `/voices` on :9880 or `voices.yaml`.

**Emotion engine** (2026-09-11): :9880 speaks with the Web-UI-trained models
(`qiqi_web` / `hu_tao_web`) and auto-routes every line to an emotion reference
clip — explicit `[sad]` tags, lexicon+punctuation detection, or `"emotion"` in the
API call. Details: [docs/EMOTION_ENGINE.md](docs/EMOTION_ENGINE.md).

**Per-voice switches:** `starlight voice voices [qiqi|hu_tao|both] [on|off]`
(or `GET :9880/voice-state`, `POST :9880/voice/disable {"voice":"qiqi"}`).
Off voices free their VRAM and speak via Pocket fallback instead; state persists
across restarts (`voice_state.json`).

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
