<div align="center">

# ✦ Starlight Engine

**A local-first, real-time voice and desktop assistant for Linux.**

Moonlight · Zero Two · Orbit Setup · Terminal Mission Control

[![Linux](https://img.shields.io/badge/platform-Linux-1793D1?logo=linux&logoColor=white)](docs/INSTALL.md)
[![Python](https://img.shields.io/badge/runtime-Python%203.11-3776AB?logo=python&logoColor=white)](docs/INSTALL.md)
[![Models](https://img.shields.io/badge/models-Bring%20your%20own-FFCC4D)](docs/MODELS.md)
[![Release](https://img.shields.io/badge/status-Development%20preview-8B5CF6)](docs/RELEASE.md)

[Installation](docs/INSTALL.md) · [Architecture](docs/ARCHITECTURE.md) · [Model setup](docs/MODELS.md) · [Release notes](docs/RELEASE.md)

</div>

## What is Starlight Engine?

Starlight Engine is a Linux-native assistant that turns natural speech or typed requests into conversational answers and real, model-selected computer actions. Its terminal interface provides live activity, voice and model settings, microphone diagnostics, conversation history, and resource monitoring.

- **Voice:** FireRed VAD, Parakeet Unified ASR, configurable local llama.cpp or cloud inference, and GSV-TTS-Lite.
- **Agent:** native shell, file, browser, desktop, and process capabilities, with bounded execution, receipts, cancellation, and independent verification.
- **Conversation:** turn-scoped feedback can acknowledge slow requests and report observed progress while execution continues. Quick replies remain concise.
- **Recovery:** encrypted local chat response recovery, persistent request-ID fencing, and explicit uncertain outcomes rather than automatic command replay.
- **UI:** Textual terminal cockpit, Moonlight and Zero Two personas, and optional web/HUD clients.

No mandatory wake word or speaker verification is required for natural voice turns. The microphone can be muted independently. Voice, model, and access settings remain under the local user's control.

## Quick start

This repository is currently access-controlled. Authenticate to GitHub before cloning; keep credentials in your normal Git credential manager, never in a command URL.

```bash
git clone https://github.com/Starlightmii/starlight-engine.git
cd starlight-engine

# Explore the supplied Orbit 2.9 experience without changing the system.
bash install.sh --preview

# Real, read-only install preflight.
bash install.sh --check

# Install the terminal interface in an isolated Python 3.11 environment.
bash install.sh --yes

# Optional original Orbit sound cues during real interactive installation.
bash install.sh --sound
```

The default installer provisions the terminal app and its launcher, not GPU model runtimes. It does not start inference services, download model weights, install system packages, or grant root. Full local voice setup requires the compatible Python runtimes, llama.cpp binary, ASR checkpoint, GGUF model, and voice assets described in [Installation](docs/INSTALL.md) and [Models](docs/MODELS.md).

If Python 3.11 dependencies are already installed, reuse the environment:

```bash
bash install.sh --python /absolute/path/to/voice-venv/bin/python
starlight ui
```

For an inspectable release bootstrap, download the installer from a reviewed GitHub revision and execute it locally. Use the same tag with the installer’s --ref option. Do not pipe unaudited network content directly into a shell.

## Use the engine

| Command | Purpose |
|---|---|
| starlight ui | Start the configured engine and open Mission Control |
| starlight ui --setup | Reopen setup |
| starlight on | Start configured services |
| starlight off | Stop configured services |
| starlight status | Inspect configured services |
| starlight chat --help | Typed chat and durable request-result recovery |

F1 opens the dashboard, F2 chat, F4 microphone diagnostics, F5 settings, F6 Doctor, F7 memory and F8 speech-to-text in the current terminal UI. Consult the displayed key bindings for the installed version.

## Architecture

```text
Microphone / typed input
           |
     VAD + streaming ASR
           |
    Conversation supervisor
      |                   |
  Progress feedback       Native-tool agent / selected LLM
      |                   |
      +--- Speech queue --+--- Verified receipts / local memory
                  |
             GSV-Lite TTS
```

The execution loop is model-driven; the progress observer does not execute tools or expose hidden reasoning. Speech and task state use bounded queues and cancellation ownership. A separate conversation observer can report active status without replacing the underlying task.

## Requirements and model assets

- Linux desktop with a systemd user session for the full stack.
- Python 3.11 for the coordinator and terminal application; compatible separate ASR and TTS environments.
- CUDA-enabled llama.cpp and a supported NVIDIA GPU for the documented GPU profile.
- PipeWire or PulseAudio, PortAudio, Git, and optional Bubblewrap for isolated workspace programs.
- Sufficient disk and GPU memory for the chosen models. The development target is a 6 GiB NVIDIA GPU; this is not a minimum specification or a guarantee.

The LLM model and voices are provisioned separately. The repository includes only the small pre-existing FireRed vendor assets documented under engines/voice/vendor, not multi-gigabyte model bundles. See [Models](docs/MODELS.md) for selecting an existing Hugging Face repository and pinned revision.

## Development

```bash
# Orbit's own offline state-machine and terminal tests.
python3 scripts/orbit/test_orbit.py

# Read-only plan and simulated recovery checks.
bash scripts/orbit/orbit-demo.sh --verify-demo

# Backend regression tests in a prepared Python 3.11 environment.
PYTHONPATH="$PWD:$PWD/engines/voice:$PWD/engines/audio:$PWD/engines/voice/tests" \
  python3.11 -m pytest -q engines/voice/tests/test_conversation_feedback.py \
  engines/voice/tests/test_durable_chat_receipts.py \
  engines/voice/tests/test_speech_scheduler.py
```

Do not run tests against a production user workspace or live desktop. Use isolated test environments. See [Release notes](docs/RELEASE.md) for measured results and remaining limitations.

## Security, privacy, and release status

Starlight Engine is a development preview, not a production-grade autonomous system. Computer actions can have real side effects. Use the workspace execution mode for untrusted experiments and the system mode only when you intend to allow ordinary user-level host actions. Administrative requests require the configured authorization flow. Native AEC remains experimental; physical interruption and broad task reliability are not fully validated.

Cloud inference, when configured, can send request data to the chosen provider. Local response encryption protects stored ciphertext but not an already compromised local user account. Keep provider credentials, private voice assets, logs, conversation archives, and model weights outside Git.

No open-source license has been selected for the project itself. Do not infer redistribution rights from repository access. Third-party components and models retain their respective licenses.

<div align="center">

**Built as Starlight Engine by Starlightmii.**

</div>
