<div align="center">

# ✦ Starlight Engine · Documentation

**Learn it. Configure it. Understand it.**

[← Project home](../README.md) · [Model hub](https://huggingface.co/Starlightmii) · [Release notes](RELEASE.md)

</div>

## 01 / Start here

| Guide | What you will find |
|:---|:---|
| [Installation](INSTALL.md) | Orbit preview, terminal setup, model/runtime requirements and full-service preflight |
| [Model assets](MODELS.md) | Configurable LLM, ASR, voices, and explicit pinned Hugging Face downloads |
| [Architecture](ARCHITECTURE.md) | Pipeline, services, ownership and source layout |
| [Orbit 2.9](../scripts/orbit/README.md) | Offline guided setup and recovery simulations |
| [Release notes](RELEASE.md) | Verified checks, limitations, and source boundary |

## 02 / Operate the engine

| Guide | Topic |
|:---|:---|
| [Settings and live status](SETTINGS_AND_LIVE_STATUS.md) | Runtime settings, readiness, and status |
| [TUI specification](TUI_SPEC.md) | Terminal interface design |
| [Hardware Doctor](HARDWARE-DOCTOR.md) | Resource and dependency diagnostics |
| [Runbook](RUNBOOK.md) | Operational procedures and troubleshooting |
| [Maintenance](MAINTENANCE.md) | Maintenance workflows |

## 03 / Voice and interaction

| Guide | Topic |
|:---|:---|
| [Real-time pipeline](REAL-TIME-PIPELINE.md) | Audio and inference flow |
| [ASR model](ASR-MODEL.md) | Speech recognition |
| [Custom voice studio](CUSTOM-VOICE-STUDIO.md) | Voice assets and customization |
| [Emotion engine](EMOTION_ENGINE.md) | Expressive speech design |
| [Turn taking](JARVIS_TURN_TAKING.md) | Conversation ownership and interruption |
| [Native AEC](JARVIS_NATIVE_AEC.md) | Experimental echo-cancellation architecture |
| [Progress feedback](JARVIS_PROGRESS.md) | Task progress and speech behavior |
| [Power and wake lock](POWER_MODES.md) | CPU wake phrases, GPU controls, J.A.R.V.I.S. and cat styles |

## 04 / Agent and execution

| Guide | Topic |
|:---|:---|
| [Universal agent](UNIVERSAL_AGENT.md) | Model-selected tools and execution |
| [Desktop control](DESKTOP_CONTROL.md) | Desktop capabilities and boundaries |
| [Administrative requests](ADMINISTRATIVE_REQUESTS.md) | Authorization for administrative operations |
| [Task runtime](JARVIS_RUNTIME.md) | Task state and recovery |
| [Independent jobs](JARVIS_INDEPENDENT_JOBS.md) | Background execution design |
| [Step contracts](JARVIS_STEP_CONTRACTS.md) | Verification and execution contracts |
| [Local brain](LOCAL_BRAIN.md) | Local model integration |

## 05 / Developer reference

| Guide | Topic |
|:---|:---|
| [API](API.md) | Service interfaces |
| [Project layout](PROJECT_LAYOUT.md) | Repository organization |
| [Modules](MODULES.md) | Engine modules |
| [Voice API acceptance](VOICE-API-ACCEPTANCE.md) | Acceptance-test design |
| [Changelog](../CHANGELOG.md) | Development history |
| [Source manifest](../MANIFEST.md) | Included and excluded release content |

> [!IMPORTANT]
> Some engineering notes document earlier milestones or proposed capabilities. They are not all deployment instructions or evidence of current behavior. Prefer Installation, Architecture, Models, and Release notes for the current source snapshot; confirm live capabilities through the installed engine.

---

[Back to Starlight Engine](../README.md)
