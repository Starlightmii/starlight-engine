# Starlight Engine — canonical project layout

The checkout is the source of truth for the local engine and UI. On this
development host it is `/home/starlight/Projects/starlight`.

| Path | Responsibility |
|---|---|
| `bin/starlight`, `main.py`, `cli/` | Canonical shell and Python entry points |
| `packages/cli/` | Node launcher for a provisioned checkout |
| `engines/core/`, `core/` | Engine and event infrastructure |
| `engines/voice/` | VAD, realtime coordination, local inference, memory integration |
| `engines/voice/tui4/` | Supported terminal UI |
| `engines/asr_service/` | Parakeet streaming ASR |
| `engines/tts/` | GSV-Lite synthesis and playback |
| `models/` | Canonical local GGUF model |
| `services/`, `runtime/` | Canonical service and timer definitions |
| `config/` | Source configuration and runtime context environment |
| `scripts/`, `tools/`, `tests/` | Maintenance, diagnostics, and regression checks |
| `local/assets/voices/`, `local/assets/gsv/` | Actual local trained voice assets and shared TTS models |
| `local/systemd/` | Machine-specific systemd overrides |
| `local/` | Ignored private asset catalog, settings, state and environment links |

The old `~/.hermes/moonlight-tts` and `~/.cache/gsv` locations remain
compatibility symlinks. The duplicate MiniCPM GGUF under
`/opt/starlight-venvs/models` points to the byte-identical project copy.
Installed core systemd units point to their repository sources; machine-
specific overrides point to `local/systemd`.

The virtual environments remain under /opt because installed Python entry
points can contain absolute interpreter paths. XDG state, the memory vault,
training datasets, and other shared files remain at their normal locations;
the `local/` catalog provides one place to access them. Do not commit local/
or model weights. Do not recursively follow the asset/state links when
building a release archive.

Run `python3 scripts/organize_local.py` to audit the layout; `--apply`
links identical service definitions and model copies and clears only
known ignored generated caches. The optional `--relocate-voice-assets`
operation requires both the voice and TTS services stopped. It checks the
filesystem and leaves compatibility symlinks rather than copying or
deleting trained data. Historical speech output, design references, user
memories and alternative models are intentionally retained.

Local inference uses `engines/voice/local_inference.py`, counts rendered
chat tokens using the installed llama.cpp API, trims oldest history turns
before inference, and never replays a partial stream after a disconnect.
The current 6 GiB GPU stability cap is 8192 context tokens. A fresh-machine
dependency and model provisioning installer remains a separate task.
