# Changelog

## 2026-12-15 — development snapshot

- Natural turn-scoped feedback, verified milestones and durable encrypted typed-chat recovery.
- Native AEC route safeguards and improved trace/storage handling.
- Source-only release checkout, Orbit 2.9, real installer cues, portable systemd rendering, pinned model retrieval and private Hugging Face source mirror helper.
- See [release evidence and limitations](docs/RELEASE.md).

# 📜 Changelog

All notable changes to **Starlight Engine** 🌙

## [1.0.0] — 2026-08-27 🎉

### ✨ Added
- 🤝 **Frontend + backend merged** into one npm-workspaces monorepo
- ⚡ `@starlight/cli` — zero-dep global launcher (`starlight up/hud/cockpit/status/…`)
- 🎨 `@starlight/hud` — live holo-deck v0.4.0 merged as `packages/hud`
- 🖼️ Production HUD server with full engine proxy (SSE streaming + WebSocket upgrade)
- 📚 Docs suite: README + ARCHITECTURE + MODULES + API + INSTALL, with real product GIFs
- ☁️ Voice weights mirrored privately to HuggingFace (`pankajis95/moonlight-tts-qiqi` / `-mi`)

### 🐛 Fixed
- 🚀 `main.py engine` now actually boots :8771 (was swallowed by CLI dispatch)
- 💓 `avatar_state` emitter crash-loop (`UnboundLocalError`) — streams clean at 10Hz
- 🧹 EADDRINUSE handling in `starlight up` (port-probe reuse)

## [0.9.0] — 2026-08-27 🖥️

### ✨ Added
- 🖥️ **Cockpit v1.1** — visual quality pass: intentional composition, zero ghost glyphs
- 🎭 4 render modes (ASCII/WAVE/HOLO/CONSTRUCT) sharing one Scene→Field→Renderer pipeline
- 💓 State-driven entity breathing (radial_scale), persona geometry (horns/halo)
- ⚙️ AUTO quality governor, `/freeze` + `/state` inspection commands

## [0.8.0] — 2026-08-26 🌌

### ✨ Added
- 🌌 TUI v4.0–v4.4 (wave-4): living starfield, Lumi mascot, typing sparkle, persona stage glyphs, constellation links
- 🎯 TUI v3.22–v3.28 (wave-3): Focus Protocol, Mission Report, Threat Board, Mission Modes, Calm Mode, dual commentary, Goodnight Protocol
