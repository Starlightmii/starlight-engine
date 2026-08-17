# 🌙 Moonlight/Starlight Real-Time Voice Pipeline — Comprehensive Report

**Generated:** 2026-08-15 20:45  
**Repo:** `~/Projects/starlight/` (56 commits, master branch)  
**Status:** 11/11 tests passing, E2E pipeline functional

---

## 1. Hardware & System

| Component | Spec |
|---|---|
| OS | Arch Linux 7.1.5-arch1-2 (Hyprland) |
| CPU | 12th Gen Intel Core i5-12450HX (12 core) |
| RAM | 23GB (14GB used, 34GB zram swap) |
| GPU | NVIDIA RTX 3050 6GB Laptop GPU |
| Driver | 610.43.03 (CUDA 13.0) |
| Mic | `alsa_input.pci-0000_00_1f.3.analog-stereo` at 35% gain |
| Audio | PipeWire/PulseAudio |
| Location | Jaipur, Rajasthan (high ambient noise ~18k RMS) |

---

## 2. AI Models & GPU Budget (6144 MB total)

| Model | VRAM | Device | Endpoint | Purpose |
|---|---|---|---|---|
| Nemotron 3.5 ASR 0.6B | ~1,300 MB | GPU FP16 | WS :8765 / HTTP :8766 | Speech-to-text (en-US + hi-IN) |
| MiniCPM5-1B Q4_K_M | 782 MB | GPU | llama-server :8081 | Local LLM (185 tok/s, `enable_thinking=false`) |
| GPT-SoVITS v2ProPlus | ~1,500 MB | GPU FP16 | :9880 | Quality TTS (Qiqi voice) |
| Kokoro Fast TTS | 0 MB | CPU | :9881 (not available) | Fast TTS fallback (af_sky voice) |
| OpenWakeWord | ~50 MB | CPU ONNX | In-process | Wake word detection (moonlight + zero_two) |
| Silero VAD | ~20 MB | CPU | In-process | Voice activity detection |
| ECAPA-TDNN | ~80 MB | CPU | In-process | Speaker verification |

**Total GPU: ~3,600 MB (58%) | Free: ~2,500 MB (42%)**

---

## 3. Dependencies

### Python venv: `/run/media/starlight/Data Storage/MOONLIGHT V2/.venv/`
- Python 3.11.15
- torch 2.12.1+cu130, torchaudio 2.11.0+cu130
- numpy 2.4.3, scipy 1.17.1, soundfile 0.14.0
- sounddevice 0.5.5, websockets 15.0.1
- speechbrain 1.1.0 (ECAPA-TDNN speaker verify)
- NeMo collections (Nemotron ASR)

### System tools:
- `llama-server` — llama.cpp-cuda b10433 (paru-installed)
- `nvidia-smi` — NVIDIA driver 610.43.03
- `pactl` — PipeWire/PulseAudio
- `systemctl --user` — 26 systemd units
- `git` — Starlightmii GitHub

---

## 4. Services (7 core + 19 ecosystem)

### Core Voice Pipeline (7):
| Service | Port | Status | VRAM |
|---|---|---|---|
| starlight-voice-loop | bg | ✅ Running | — |
| starlight-asr | :8765/:8766 | ✅ Running | ~1,300 MB |
| moonlight-tts | :9880 | ✅ Running | ~1,500 MB |
| starlight-llm | :8081 | ✅ Running | 782 MB |
| starlight-engine | :8771 | ✅ Running | — |
| omniroute | :20128 | ✅ Running | 0 MB |
| starlight-discovery | :8773 | ❌ Down | — |

### Ecosystem (19): briefing, dashboard, daily-digest, disk-watchdog, fix-mic-gain, git-sync, gpu-manager, graph-maint, graph-styler, moonlight-memory, moonlight-soul, session-export, system-health, tg-companion, ui, wiki-dreaming, wiki-lint, wiki-nightly, wiki-seed

---

## 5. Pipeline Architecture

```
┌──────────┐    ┌──────────┐    ┌──────────┐    ┌──────────┐
│   MIC    │───▶│   WAKE   │───▶│  VERIFY  │───▶│ CMD BUF  │
│ 44100Hz  │    │ ONNX CPU │    │ ECAPA    │    │ VAD 0.35 │
│ →16kHz   │    │ 0.3 thr  │    │ 0.02 thr │    │ 0.5s sil │
└──────────┘    └──────────┘    └──────────┘    └─────┬────┘
                                                      │
                  ┌───────────────────────────────────┘
                  ▼
┌──────────┐    ┌──────────────────┐    ┌──────────┐
│   ASR    │───▶│   LLM (Stream)   │───▶│   TTS    │
│ Nemotron │    │ MiniCPM5 / Cloud │    │ GPT-SoVITS│
│ GPU FP16 │    │ SSE → sentences  │    │ GPU FP16 │
│ :8765    │    │ :8081 / :20128   │    │ :9880    │
│ 3-4s     │    │ 0.3-1s (local)   │    │ 1.5-3s/s │
└──────────┘    └──────────────────┘    └────┬────┘
                                               │
┌──────────┐    ┌──────────────────┐          │
│ SPEAKER  │◀───│  BARGE-IN        │◀─────────┘
│ sd.play()│    │  RMS 0.12, 0.5s  │   TTS plays
└──────────┘    └──────────────────┘   while LLM
                                         still streams

┌────────────────────────────────────────────────────┐
│  CONVERSATION MODE: 10s follow-up after TTS       │
│  (no wake word needed, VAD auto-detects speech)   │
└────────────────────────────────────────────────────┘
```

---

## 6. Features Built (25+)

### Pipeline:
- ✅ Mic Capture — 44100Hz native → 16000Hz resampled, PipeWire default
- ✅ Wake Word (ONNX) — moonlight + zero_two, 0.3 threshold
- ✅ Speaker Verify — ECAPA-TDNN, threshold 0.02, cache 120s, bypass >2.5s
- ✅ VAD — Silero VAD, speech_confidence 0.35, silence 0.5s
- ✅ ASR — Nemotron 3.5 0.6B GPU FP16, en-US+hi-IN
- ✅ LLM — MiniCPM5-1B (local) + OmniRouter (cloud), 3 modes
- ✅ Streaming LLM→TTS — SSE streaming, speak first sentence while LLM generates
- ✅ TTS — GPT-SoVITS v2ProPlus FP16, qiqi voice, /resume before /say
- ✅ Barge-in — sd.stop(), RMS 0.12 threshold, 0.5s duration
- ✅ Conversation Mode — 10s follow-up window after TTS

### Audio:
- ✅ AEC Filter, Mic Routing Fix, Mic Gain 35%, Backchannel Disabled, Noise Filter

### LLM:
- ✅ enable_thinking=false, Hindi Strip, Emoji Strip, English-Only Prompts, Cloud Fallback, Conversation History

### CLI & TUI:
- ✅ starlight CLI, On/Off Switches (tts/asr/wake/gpu), Live TUI Dashboard (7fps, 8 panels), 11-test suite

### Infrastructure:
- ✅ 7 systemd services, 26 total units, 56 git commits

---

## 7. Latency Breakdown (Local Mode)

| Stage | Time | Device | Status |
|---|---|---|---|
| Wake Detection | ~0.1s | CPU (ONNX) | ✅ |
| Command Buffer | ~2-5s | CPU | ✅ VAD 0.35 + 0.5s silence |
| Speaker Verify | ~0.2s | CPU | ⚠️ Threshold 0.02 (very lenient) |
| ASR (Nemotron) | ~3-4s | GPU FP16 | ✅ en-US first |
| LLM (MiniCPM5) | ~0.3-1s | GPU | ✅ 185 tok/s |
| TTS (GPT-SoVITS) | ~1.5-3s/sentence | GPU FP16 | ⚠️ 1.5-6.8x RTF |
| **TOTAL (local)** | **~7-10s** | | |
| **TOTAL (cloud)** | **~14-20s** | | |

---

## 8. CLI Commands

```bash
starlight voice start|stop|status
starlight voice mode <local|both|omni>
starlight voice gpu <on|off>      # Load/unload all GPU models
starlight voice tts <on|off>      # Enable/disable TTS
starlight voice asr <on|off>      # Enable/disable ASR
starlight voice wake <on|off>     # Enable/disable wake detection
starlight voice ui                # Live terminal dashboard
starlight voice test-wake         # Fire synthetic wake events
starlight test <gpu|audio|asr|tts|llm|pipeline|latency>
starlight llm-chat '<msg>'
starlight tts-say <voice> '<text>'
starlight diagnose
```

---

## 9. Issues & Bottlenecks

### 🔴 Critical (2):

**1. TTS RTF 1.5-6.8x** — GPT-SoVITS takes 7.7s to generate 1.14s audio
- Biggest latency bottleneck
- Kokoro :9881 exists (1.16s) but `kokoro_available=false`
- Fix: Enable Kokoro for short sentences, GPT-SoVITS for long

**2. ASR Slow** — Nemotron takes 3-5s per transcription
- Sequential language attempts (en-US, then hi-IN)
- WAV file write → NeMo inference → WAV file delete
- Not streaming — full audio batched at once
- Fix: Streaming ASR or smaller model (Whisper-tiny)

### 🟡 Moderate (4):

**3. Speaker Verify Score Low (~0.14)** — was 0.86
- Threshold set to 0.02 (basically disabled)
- Bypass for duration >2.5s
- Fix: Re-enroll with clean 16kHz mono audio

**4. Cloud LLM OmniRouter** — Often times out (8s+ or 502)
- Model 'alive' (deepseek-v4-flash-free) frequently down
- Fix: Stay on local mode (reliable, 1s)

**5. GPU VRAM Tight** — 6144 MB total, 3 models = ~3,600 MB
- Mi (second GPT-SoVITS voice) causes OOM
- No room for 4th model on GPU

**6. Barge-in False Triggers** — User's own echo can interrupt TTS
- RMS raised to 0.12, duration to 0.5s
- Proper fix: AEC tuning needed

### 🟢 Minor (3):

**7.** Mic gain resets (external process overrides)  
**8.** Kokoro TTS not available  
**9.** Discovery service down (not critical)

---

## 10. Comparison: Before vs After

| Metric | Before | After |
|---|---|---|
| Total latency | 15-42s | 7-10s (local) |
| LLM response | 7-30s (cloud) | 0.3-1s (local) |
| ASR language | auto (Chinese!) | en-US + hi-IN |
| TTS playback | Not playing | Playing (all sentences) |
| TTS start time | After full LLM | Before LLM done (streaming) |
| Wake threshold | 0.4 | 0.3 |
| VAD speech detect | 0.5 | 0.35 |
| Silence detection | Blocked by semantic VAD | 0.5s (semVAD disabled) |
| Barge-in | sd.stop() missing | sd.stop() + 0.12 RMS |
| Backchannel beep | Playing hmm.wav | Disabled |
| Hindi in response | Sometimes | Auto-stripped |
| Conversation mode | Not implemented | 10s follow-up window |
| CLI switches | gpu only | +tts/asr/wake on/off |
| Tests | Ad-hoc | 11/11 automated |
| Commits | 0 | 56 |

---

## 11. Recommended Next Steps

### 🔴 High Impact:
1. **Switch to Kokoro TTS as primary** (saves ~4s/sentence) → 3-4s total
2. **Enable ASR streaming mode** (saves 2-3s) → send chunks while recording
3. **Whisper-tiny ASR fallback** (saves 2s on empty results)

### 🟡 Medium Impact:
4. **Re-enroll speaker embedding** → restore verify to 0.15 threshold
5. **Tune AEC filter** → fix barge-in false triggers
6. **Wake word statistics** → auto-tune threshold

### 🟢 Nice to Have:
7. Pipecat/LiveKit integration for true streaming
8. VAD-based audio trimming before ASR
9. Conversation memory persistence
10. Bilingual Hindi/English mode toggle

---

## 12. Project Statistics

| Metric | Value |
|---|---|
| Total Python LOC | ~86,600 lines (includes GPT-SoVITS library) |
| Core pipeline LOC | ~4,500 lines (main.py, voice_loop.py, realtime_voice.py, etc.) |
| Git commits | 56 |
| Systemd services | 26 (7 core + 19 ecosystem) |
| AI models | 8 (3 GPU + 5 CPU) |
| Test suite | 11/11 passing |
| Best latency | 7s (local mode, streaming TTS) |
| Target latency | 3-4s (with Kokoro + ASR streaming) |
