# Starlight Engine — Asset & Storage Manifest

Single source of truth for where every asset lives. The repo is **code-only**;
all heavy assets (models, weights, voice trees) live outside git and are
symlinked or referenced by absolute path.

## Directory layout (post-reorg 2026-08-27)

```
~/Projects/starlight/
├── main.py                  # unified entry: dispatch → switchboard | engine
├── cli/switchboard.py       # 22-service management CLI (`starlight <cmd>`)
├── config/master.yaml       # toggles + providers (hot-reload)
├── core/                    # event_bus, toggles, watchdog (engine internals)
├── engines/
│   ├── core/                # :8771 REST/WS/SSE service + voice-loop bridge
│   ├── voice/               # voice loop :8760, wake, VAD, cockpit, tui3
│   │   └── data → ~/.hermes/moonlight-voice/data   (symlink)
│   ├── asr/                 # Nemotron 0.6B WS :8765 / admin :8766
│   ├── tts/                 # GPT-SoVITS :9880 + Kokoro :9881
│   │   ├── qiqi_tts → ~/.hermes/moonlight-tts/qiqi_tts   (symlink)
│   │   └── mi_tts   → ~/.hermes/moonlight-tts/mi_tts     (symlink)
│   ├── llm/                 # LLM client (OmniRouter :20128 / local :8081)
│   ├── audio/               # mic capture + fix_mic_gain
│   └── visual/              # visual core primitives
├── packages/
│   ├── cli/                 # @starlight/cli — zero-dep global launcher
│   └── hud/                 # @starlight/hud — React+three.js HUD (prod :5174)
├── services/                # systemd --user unit files (source of truth)
├── scripts/                 # operational scripts (gpu_manager, moon_soul, …)
├── data/                    # runtime data + caches (gitignored, regenerable)
│   ├── audio_cache/         # TTS phrase cache
│   ├── cache/               # general cache
│   └── logs/                # runtime logs
└── docs/                    # README + ARCHITECTURE/MODULES/API/INSTALL + assets
```

## Managed assets (symlinked from ~/.hermes — never in git)

| Project path | Symlink target | Size |
|---|---|---|
| engines/tts/qiqi_tts | ~/.hermes/moonlight-tts/qiqi_tts | ~5.4 GB |
| engines/tts/mi_tts | ~/.hermes/moonlight-tts/mi_tts | ~314 MB |
| engines/voice/data | ~/.hermes/moonlight-voice/data | ~27 MB |

## Model storage (outside repo)

| Model | Location | Loaded by |
|---|---|---|
| TTS voices (Qiqi+Mi FP16) | ~/.hermes/moonlight-tts/{qiqi,mi}_tts/ | moonlight-tts.service :9880 |
| ASR Nemotron 0.6B .nemo | ~/.cache/huggingface/hub/models--nvidia--nemotron-3.5-asr-streaming-0.6b/ | starlight-asr.service :8765 |
| Wake word ONNX | ~/.hermes/moonlight-voice/data/wakeword_models/ | voice loop |
| Speaker embedding | ~/.hermes/moonlight-voice/data/biometrics/ | voice loop |
| LLM GGUF (local) | /opt/starlight-venvs/models/ | starlight-llm.service :8081 |

## Python venvs (ext4, not NTFS)

| Venv | Purpose |
|---|---|
| /opt/starlight-venvs/moonlight-v2/bin/python3 | ASR + TTS + voice-loop + engine launchers |
| ~/.hermes/moonlight-tts/.venv | TTS server runtime |

## Ports

| Port | Service |
|---|---|
| :8760 | voice loop HTTP (health/stats/events/perf/sysmon, POST /chat) |
| :8765/:8766 | ASR WebSocket / admin |
| :8771 | engine core REST/WS/SSE |
| :9880 | TTS GPT-SoVITS (Qiqi + Mi FP16) |
| :9881 | TTS Kokoro fast (dormant) |
| :20128 | LLM router (OmniRouter) |
| :8081 | local LLM (llama.cpp) |
| :4300 | status dashboard |
| :5199/:5174 | HUD dev / prod |

## Frontend ↔ Backend wiring

The HUD (`packages/hud`) is **strictly read-only** vs the engine. All backend
access goes through a proxy prefix table — identical in dev (vite) and prod
(server.mjs):

| Prefix | Target | Notes |
|---|---|---|
| /engine | :8771 | REST + SSE (/events) + WS (/ws) |
| /tts | :9880 | GPT-SoVITS |
| /fast | :9881 | Kokoro fast TTS |
| /asr | :8765 | ASR WS |
| /router | :20128 | OmniRouter (health = /healthz) |
| /loop | :8760 | voice loop (POST /chat) |

Both `packages/hud/vite.config.ts` and `packages/hud/server.mjs` must keep
this table in sync.
