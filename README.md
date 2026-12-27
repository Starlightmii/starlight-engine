<div align="center">

# ✦ STARLIGHT ENGINE

<img src="docs/assets/starlight-banner.png" width="100%" alt="Starlight Engine concept artwork: a glowing moon and orbital voice interface against a midnight-blue landscape." />

### Your voice. Your computer. Your intelligence.

A local-first voice assistant and autonomous desktop agent for Linux.

<sub>Header artwork is a concept illustration; use the documented commands below.</sub>

**Moonlight · Zero Two · Mission Control · Orbit 2.9**

[![Platform](https://img.shields.io/badge/Linux-Desktop-1793D1?style=flat-square&logo=linux&logoColor=white)](docs/INSTALL.md) [![Runtime](https://img.shields.io/badge/Python-3.11-3776AB?style=flat-square&logo=python&logoColor=white)](docs/INSTALL.md) [![Inference](https://img.shields.io/badge/Inference-llama.cpp-8267DD?style=flat-square)](docs/MODELS.md) [![Orbit](https://img.shields.io/badge/Orbit-2.9-9D7FEA?style=flat-square)](scripts/orbit/README.md) [![Hugging Face](https://img.shields.io/badge/Models-Starlightmii-FFCC4D?style=flat-square&logo=huggingface&logoColor=black)](https://huggingface.co/Starlightmii)

[![Status](https://img.shields.io/badge/Release-Development%20preview-64748B?style=flat-square)](docs/RELEASE.md)

[**Get started**](#get-started) · [**Architecture**](#architecture) · [**Model assets**](docs/MODELS.md) · [**Documentation**](docs/README.md)

</div>

---

## ✧ A different kind of assistant

Starlight Engine is built for a computer that feels conversational, not just a chatbot that returns text. Speak naturally, ask for real work, and follow the assistant as it reasons, executes tools, checks results, and speaks back.

Run the core pipeline locally with your own models. Connect an optional cloud inference endpoint when you need it. Choose a voice persona, keep control of your microphone, and inspect what the engine is doing from Mission Control.

> [!NOTE]
> Starlight Engine is an actively developed preview. The goal is natural, responsive interaction with reliable computer actions; fully independent spoken conversation during long tasks and physical acoustic interruption still need validation.

## ✧ Experience

<div align="center">

<img src="docs/assets/mission-control-art.png" width="880" alt="Concept illustration of Mission Control with a luminous AI orb, voice waveforms, and desktop tool panels." />

<sub>Mission Control — concept artwork, not a live screenshot.</sub>

</div>

| **Moonlight** | **Zero Two** |
|:---|:---|
| A calm conversational persona. | An expressive alternate persona. |
| Natural voice, local memory, and the same agent capabilities. | Switch voices while keeping the engine and tools consistent. |

| Capability | What the engine provides |
|:---|:---|
| 🎙️ Natural voice | FireRed VAD and Parakeet Unified ASR; no mandatory wake word or speaker verification. |
| 🧠 Local intelligence | Configurable llama.cpp inference, with an optional cloud provider and fallback routing. |
| ⚡ Real computer actions | Model-selected shell, file, process, browser, and desktop tools with execution receipts. |
| 💬 Conversational feedback | Short acknowledgments and observed progress while substantial tasks continue. |
| 🔊 Expressive speech | Starlight GGML TTS (native C++20/CUDA), ordered speech segments, and turn-scoped cancellation. |
| 🛡️ Recovery and control | Encrypted typed-chat response recovery, duplicate request fencing, and explicit uncertain outcomes. |
| 🖥️ Mission Control | Terminal dashboard, chat, live activity, microphone diagnostics, settings, memory, and Doctor. |
| ◉ Orbit setup | Interactive installation preview, accessibility options, and opt-in original sound cues. |

## Get started

**01 · Acquire the source**

The repository is access-controlled. Sign in to GitHub using your normal credential manager before cloning.

```bash
git clone https://github.com/Starlightmii/starlight-engine.git
cd starlight-engine
```

**02 · Explore Orbit**

```bash
bash install.sh --preview --sound
```

Orbit 2.9 is an offline interactive preview of the setup experience. It does not install dependencies, transfer models, or modify services. Use `--plain` for reduced motion and omit `--sound` for silent setup.

**03 · Install the terminal application**

```bash
bash install.sh --check
bash install.sh --yes
```

Already have a prepared Python 3.11 voice environment? Reuse it instead of creating another one:

```bash
bash install.sh --python /absolute/path/to/voice-venv/bin/python
```

**04 · Provision the voice stack**

The default installer sets up the terminal app and launcher only. It does **not** download inference weights or install GPU runtimes. The [full installation guide](docs/INSTALL.md) covers the explicit model paths, compatible ASR/TTS environments, llama.cpp binary, and systemd user-service preflight.

After configuring the local stack:

```bash
starlight ui
```

> [!TIP]
> Keep one canonical checkout named `starlight-engine`. Reuse existing environments and model files rather than creating duplicate installations. A fresh GPU host still requires manual runtime provisioning and verification.

## Architecture

```mermaid
flowchart TD
    MIC["Microphone"] --> VAD["FireRed VAD"]
    VAD --> ASR["Parakeet Unified ASR"]
    TEXT["Typed input"] --> TURN["Conversation coordinator"]
    ASR --> TURN
    TURN --> BRAIN["Configured LLM / native-tool agent"]
    TURN --> FEEDBACK["Turn-owned feedback observer"]
    BRAIN --> TOOLS["Shell · files · browser · desktop · processes"]
    TOOLS --> RECEIPTS["Observed results and receipts"]
    RECEIPTS --> BRAIN
    RECEIPTS --> FEEDBACK
    BRAIN --> QUEUE["Ordered speech scheduler"]
    FEEDBACK --> QUEUE
    QUEUE --> TTS["Starlight GGML TTS"]
    TTS --> OUT["Audio output"]
    BRAIN --> STATE["Local conversation and task state"]
    STATE --> UI["Mission Control"]
    RECEIPTS --> UI
```

The conversational feedback observer runs independently of model/tool execution. It does not invent results, dispatch tools, or reveal hidden reasoning. The speech scheduler bounds queued updates and prioritizes the final response.

Read the [architecture guide](docs/ARCHITECTURE.md) for service responsibilities, turn ownership, and recovery boundaries.

## ✧ Mission Control

<div align="center">

<img src="docs/assets/mission-control-orbit.gif" width="550" alt="Animated concept artwork of the Starlight orb, softly pulsing waveforms and orbital rings." />

<sub>Animated Orbit concept · <a href="docs/assets/mission-control-art.png">static illustration</a></sub>

</div>


| Key / command | Purpose |
|:---|:---|
| `F1` | Dashboard and live engine status |
| `F2` | Chat |
| `/power`, `/lock`, `/unlock`, `/persona` | [Power modes, wake lock and session styles](docs/POWER_MODES.md) on F1 and F2 |
| `F4` | Microphone diagnostics |
| `F5` | Settings and providers |
| `F6` | Doctor and readiness checks |
| `F7` | Memory |
| `F8` | Speech-to-text |
| `starlight ui --setup` | Reopen onboarding |
| `starlight status` | Inspect configured services |
| `starlight on` / `starlight off` | Start / stop configured services |
| `starlight chat --help` | Typed chat and request recovery |

Use the UI’s displayed bindings for the installed version. See the [documentation hub](docs/README.md) for the complete guide map.

## ✧ Models & hardware

**Model hub:** [huggingface.co/Starlightmii](https://huggingface.co/Starlightmii)

| Layer | Development stack |
|:---|:---|
| Speech detection | FireRedVAD |
| Speech recognition | Parakeet Unified English 0.6B |
| Language model | Configurable GGUF; LFM3 1.7B and MiniCPM5 2B exercised during development |
| Inference backend | llama.cpp / optional configured cloud API |
| Speech generation | Starlight GGML TTS (`starlight-gsv2-ggml` CUDA) with native GGUF voice packs |

The engine does not require one hardcoded LLM. Large model weights and private voice bundles are managed separately from the source repository. Check model availability and access on Hugging Face using your own authenticated client, then follow [the pinned model retrieval guide](docs/MODELS.md).

The current development hardware target is an NVIDIA GPU with 6 GiB VRAM. Actual memory requirements depend on the model, context length, speech runtimes, driver overhead, and other applications. Linux, Python 3.11, Git, compatible audio services, and sufficient disk headroom are required for the documented setup.

## ✧ Evidence, not promises

The December 15 development release was tested against the following focused checks. These are historical results from the development machine, not a guarantee for every system or every task.

| Verification | Recorded result |
|:---|:---|
| Release checkout regression gate | 217 passing tests |
| Orbit 2.9 offline tests | 34 passing tests (included in the release gate) |
| Isolated agent acceptance sample | 47 of 65 cases passed; 40 task families covered |
| Conversation feedback | First update at about 1.62 s in a live test |
| Virtual WebRTC echo test | 12.73 dB echo reduction; target not reached |

Open validation gates include fresh GPU installation, physical echo cancellation and barge-in, fully concurrent spoken follow-ups, and broader independent agent benchmarks. See [release notes](docs/RELEASE.md) for scope and caveats.

## ✧ Documentation

| Guide | Start here for… |
|:---|:---|
| [Documentation hub](docs/README.md) | Complete navigation by topic |
| [Installation](docs/INSTALL.md) | Setup, preflight, model paths, service registration |
| [Models](docs/MODELS.md) | Hugging Face assets and pinned retrieval |
| [Architecture](docs/ARCHITECTURE.md) | Pipeline and service boundaries |
| [Orbit 2.9](scripts/orbit/README.md) | Interactive setup preview |
| [Release notes](docs/RELEASE.md) | Tests, limitations, and release scope |
| [Changelog](CHANGELOG.md) | Development history |

## ✧ Privacy & responsible execution

Starlight Engine can perform real user-level computer actions. Review the access mode before granting host access and keep administrative operations behind the configured authorization flow. Local mode does not require a cloud provider; configured cloud inference can send request data to that provider. Encrypted response storage is not protection against a compromised local account. Never commit API keys, private recordings, logs, conversation history, or large model files.

No project-wide open-source license has been selected. Third-party code and model assets retain their respective licenses. Repository access is not permission to redistribute them.

---

<div align="center">

**✦ Built by [Starlightmii](https://github.com/Starlightmii)**

Local intelligence. Natural conversation. Real execution.

[GitHub](https://github.com/Starlightmii/starlight-engine) · [Hugging Face](https://huggingface.co/Starlightmii)

</div>
