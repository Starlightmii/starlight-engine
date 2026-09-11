# 🔌 API Surface

All endpoints are local-only (127.0.0.1). The HUD consumes these through its proxy; anything else can too.

---

## 🧠 Engine core — :8771

| Endpoint | Method | Description |
|---|---|---|
| `/health` 🩺 | GET | `{status, uptime, services}` |
| `/events` 📡 | GET (SSE) | live event stream — the HUD's primary channel |
| `/resources` 📊 | GET | VRAM/CPU/mem snapshot (HUD polls 1 Hz) |
| `/timeline` 🕐 | GET | recent event timeline (2s poll) |
| `/debug/wake` 👂 | GET | wake-word debug (5s poll) |
| `/ws` 🔗 | WS | websocket mirror of the event bus |

📡 **Event names** (case-insensitive on the wire): `WakeDetected` · `SpeechDetected` · `ASRPartial` · `ASRCompleted` · `LLMStarted` · `LLMToken` · `LLMFinished` · `TTSStarted` · `TTSSentencePlayed` · `TTSFinished` · `AckPlaying` · `UserInterrupted` · `SpeakerRejected` · `VoiceLoopStart` · `VoiceLoopComplete` · `ResourceModeChanged` · `avatar_state`

---

## 🎤 Voice loop — :8760

| Endpoint | Method | Description |
|---|---|---|
| `/health` 🩺 | GET | `{status:"ok", running:true}` |
| `/stats` 📈 | GET | loop counters, last transcript |
| `/events` 📡 | GET (SSE) | raw loop events (bridged into :8771) |
| `/perf` ⚡ | GET | frame/latency perf |
| `/sysmon` 🖥️ | GET | system monitor snapshot |
| `/chat` 💬 | POST | `{text}` → inject typed input into the loop |

---

## 🗣️ TTS (GPT-SoVITS) — :9880

| Endpoint | Method | Description |
|---|---|---|
| `/synthesize` 🎵 | POST | `{voice: "qiqi"\|"mi", text, emotion?}` → audio |
| `/admin/state` 🛠️ | GET | loaded voices, VRAM |
| `/voice-state` 🛠️ | GET | `{enabled: {qiqi, zero_two}}` |
| `/voice/enable` / `/voice/disable` 🛠️ | POST | `{voice: "qiqi"\|"hu_tao"\|"both"}` — per-voice kill switch; state persists, disabled voices fall back to Pocket |

```bash
curl -X POST http://127.0.0.1:9880/synthesize \
  -H "Content-Type: application/json" \
  -d '{"voice":"qiqi","text":"hello starlight"}'
# emotion: "auto" (default, detects from text) | "happy|sad|angry|surprised|
#          fearful|disgusted|soft|neutral" | "none" (classic production ref)
# /say accepts the same field; both report the emotion actually used.
```

---

## 👂 ASR — :8765 / :8766

| Endpoint | Method | Description |
|---|---|---|
| `ws://:8765/ws` 🔗 | WS | streaming ASR (Nemotron 0.6B, hi-IN/en-US) |
| `:8766/health` 🩺 | GET | ASR admin health |

---

## 🤖 LLM router — :20128

OpenAI-compatible `/v1/chat/completions` via OmniRouter.

---

## 🎛️ CLI as API

```bash
starlight status | health | metrics        # 📊 read state
starlight tts-say qiqi "hello"             # 🗣️ act
starlight start|stop|restart <svc|all>     # 🎮 control
starlight logs <svc> [-f] [N]              # 📜 inspect
```
