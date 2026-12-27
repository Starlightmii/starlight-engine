# Architecture · Starlight Engine

Starlight Engine separates audio capture, inference, task execution, speech scheduling, and the terminal client. The configured runtimes run as user-level services on the local machine.

## Runtime map

| Service | Default endpoint | Responsibility |
|---|---|---|
| Voice coordinator | 127.0.0.1:8760 | VAD, capture, turn ownership, conversation, agent, speech scheduling |
| Parakeet ASR | 127.0.0.1:8780 | Streaming speech recognition and readiness |
| Starlight GGML TTS | 127.0.0.1:9880 | Native C++20/CUDA voice generation, ordered playback, cancellation |
| llama.cpp | 127.0.0.1:8081 | Configured local model and native tool calls |
| Core engine | 127.0.0.1:8771 | Local events, state and optional frontend bridge |

An optional configured cloud endpoint can handle inference. Local-only mode does not require a cloud provider.

## Turn lifecycle

1. FireRed VAD opens a natural speech turn; Parakeet produces the transcript. Typed input enters the same coordinator without ASR.
2. The selected LLM generates an answer or native tool calls. The universal agent validates arguments and records operation identity before external effects.
3. The task executes through the relevant capability. The runtime records observed results, verifies applicable outcomes, and avoids replaying uncertain effects.
4. A bounded, independent conversation-feedback observer acknowledges slow work, reports selected next actions and committed milestones, and drops obsolete updates.
5. The speech scheduler submits ordered segments to GSV-Lite TTS using turn and sequence IDs. Final speech supersedes pending progress. Cancellation fences late audio.
6. The final response and task metadata return to the client. Identified typed requests use a durable encrypted reply store and request-ID fence.

Acoustic echo cancellation and natural interruption use separate capture and playback-reference paths. Native PipeWire/WebRTC AEC remains opt-in and experimental; a graph-health check alone is not physical validation.

## Source tree

| Path | Responsibility |
|---|---|
| bin/, cli/, main.py | Launcher and service control |
| engines/voice/brain/ | Universal agent, provider, memory, task runtime, feedback and verification |
| engines/voice/desktop/ | Host tools, access policy, terminal and desktop adapters |
| engines/voice/tui4/ | Textual terminal interface |
| engines/voice/ | ASR integration, microphone ownership, turn taking, speech scheduling and receipts |
| engines/asr_service/ | Parakeet service |
| engines/tts/ | GSV-Lite inference and playback |
| engines/audio/ | Native audio integration |
| core/, engines/core/ | Event bus and core services |
| packages/, holo-deck/ | Optional visual clients |
| scripts/, services/, runtime/ | Installation, setup, verification and service templates |
| tests/, engines/*/tests/ | Regression and integration checks |
| scripts/orbit/ | Exact Orbit 2.9 preview plus live cue integration |

## Trust and state

Tool output, web pages, files, and conversation history are data, not instructions. Workspace execution and full user-level host execution are distinct access modes. Administrative operations follow the configured authorization path. The runtime does not need blanket root access.

Private configuration, model caches, conversation data, diagnostics and encrypted response keys live in user-local storage outside the release source. A request-ID fence is not a guarantee that an interrupted external action never happened. Inspect actual effects before retrying.

See [Installation](INSTALL.md), [Models](MODELS.md), and [Release notes](RELEASE.md) for deployment requirements and measured limitations.
