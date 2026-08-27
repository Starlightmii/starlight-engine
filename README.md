# 🌙 Starlight Engine

**Moonlight OS** — a realtime AI voice + visual companion runtime. Python engine core (voice loop, ASR, TTS, LLM routing, telemetry) merged with an npm-modular frontend: the Jarvis-style **HUD** and a terminal-native **cockpit**.

One repo, one launcher, installable modules — the same shape as `codex` / `claude-code`: clone, `npm install`, `npm i -g ./packages/cli`, then `starlight up`.

```
┌─────────────────────────────────────────────────────────────────┐
│                        STARLIGHT ENGINE                          │
│                                                                  │
│  Python core (main.py)                npm workspaces (packages/) │
│  ┌────────────────────────┐           ┌───────────────────────┐ │
│  │ EventBus · Toggles     │   SSE     │ @starlight/hud        │ │
│  │ Watchdog · Engine :8771│◄──────────│ React18+three.js HUD  │ │
│  │ Voice loop :8760       │   REST    │ :5199 dev / :5174 prod│ │
│  │ ASR ws :8765           │           ├───────────────────────┤ │
│  │ TTS GPT-SoVITS :9880   │           │ @starlight/cli        │ │
│  │ LLM router :20128      │           │ npm -g launcher       │ │
│  └────────────────────────┘           └───────────────────────┘ │
│                                                                  │
│  Terminal UIs (pure stdlib curses)                               │
│  ┌────────────────────────────────────────────────────────────┐ │
│  │ cockpit — MODE: ASCII / WAVE / HOLO / CONSTRUCT            │ │
│  │ tui v4  — starfield, Lumi mascot, mission modes            │ │
│  └────────────────────────────────────────────────────────────┘ │
└─────────────────────────────────────────────────────────────────┘
```

## Quickstart

```bash
git clone https://github.com/Starlightmii/starlight-engine.git
cd starlight-engine
npm install                      # installs all workspaces (packages/*)
npm i -g ./packages/cli          # global `starlight` command

starlight up                     # engine + HUD, one process group
starlight cockpit                # terminal cockpit (ASCII/WAVE/HOLO/CONSTRUCT)
starlight status                 # service table
```

> **Note:** the Python engine core expects the local model stack (TTS weights, ASR models, wake models) which are **not** in this repo — see [docs/INSTALL.md](docs/INSTALL.md). The HUD and CLI work standalone; the HUD degrades gracefully to an `ENGINE OFFLINE` state when the core is absent.

## Modules

| Package | Path | What it is |
|---|---|---|
| `@starlight/cli` | `packages/cli` | npm-installable launcher (`starlight up/hud/cockpit/status/…`). Zero deps, stdlib Node only. |
| `@starlight/hud` | `packages/hud` | Jarvis-style holographic HUD — React 18 + three.js + zustand. SSE-driven, read-only against the engine. |
| engine core | `main.py`, `core/`, `engines/`, `api/` | Python runtime: EventBus, toggles, watchdog, voice loop, ASR/TTS/LLM adapters, telemetry. |
| cockpit | `engines/voice/cockpit/` | Terminal-native realtime cockpit: 4 render modes, 7 states, personas, quality governor. |
| switchboard | `cli/switchboard.py` | The original service CLI (22 services) — everything `@starlight/cli` passes through to. |

Full module docs: [docs/MODULES.md](docs/MODULES.md) · Architecture: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · API surface: [docs/API.md](docs/API.md)

## Personas

| Persona | Vibe | Accent |
|---|---|---|
| `moonlight` | calm, soft cyan | default |
| `zero_two` | playful magenta, "darling" energy | `starlight cockpit zero_two` |

## Requirements

- **Python 3.10+** (engine core — stdlib only, no pip deps for the runtime)
- **Node 18+** (HUD + CLI modules)
- **Linux** (systemd user services, PipeWire audio) — developed on Arch + Hyprland

## License

Private — © Starlight. Not for redistribution.
