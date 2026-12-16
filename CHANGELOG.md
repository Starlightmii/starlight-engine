# Changelog

## 2026-12-16 — Nano-27pc + DSpark production cutover and final integration

- LLM now runs the built llama-dspark (PR #31372, commit `6253e3e`) with `model-Paretrix-Nano-27pc.gguf` + Lite DSpark draft (`n_max=4`, greedy, `p_min=0`), 100% GPU: 96.1 tok/s warm decode, 49.3% draft acceptance, 5,209 MiB peak VRAM solo and 5,277 MiB with ASR+TTS+LLM concurrent at 8K context. See `docs/MODELS.md`.
- Idle listen-all false-wake fix: sustained-speech (~400 ms) + adaptive ambient RMS floor gate in `engines/voice/main.py` (`_listen_all_speech_ready`), with unit tests; steady room noise no longer opens turns (0 wakes in 15 s live idle test; was 0.33 s).
- Verified on the combined stack: non-trivial `reasoning_effort` low vs high (high fixes an off-by-one that low ships), background-reasoning canary 21.0 s (handoff 15 ms), live read-only tool calling with approval gates held and zero `<think>`/`reasoning_content` leakage.
- Native PipeWire AEC, `ASR_SMART_ENDPOINT=1` first-clause TTS, cooperative background reasoning, cross-turn reasoning/KV prefix caching as documented in `docs/MODELS.md`.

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
