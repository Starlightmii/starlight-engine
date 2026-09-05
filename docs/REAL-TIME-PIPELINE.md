# 🌙 Moonlight — Full Real-Time Pipeline Description

> Canonical reference for the Starlight Engine (:8771) real-time voice pipeline.
> Last updated: 2026-08-14

## 📐 Architecture Overview

```
STARLIGHT ENGINE (:8771) — moonlight-platform.service
  MIC (CPU) → WAKE (CPU) → VERIFY (CPU) → ASR (GPU 1550MB)
  ├─ PipeWire 44.1kHz → 16kHz internal
  ├─ ONNX moonlight_v1 / zero_two_v1 (custom-trained)
  ├─ ECAPA-TDNN cosine sim >0.55 = pass
  └─ Nemotron 0.6B streaming WS :8765

  EVENT BUS (async):
  WakeDetected → SpeakerVerified → ASRPartial → ASRCompleted →
  CommandReady → LLMStarted → LLMToken → LLMFinished → TTSStarted →
  TTSSentencePlayed → TTSFinished → UserInterrupted

  LLM: CLOUD via OmniRouter :20128 (0 VRAM, "Fastest" alias)
  TTS: GPT-SoVITS v2ProPlus :9880 (Qiqi FP16 + Mi FP16, ~2889MB)
       + Kokoro-82M CPU :9881 (fast mode, 0 VRAM)
```

## 🔢 Port Map

| Service | Port | Systemd Unit | Status |
|---|---|---|---|
| Engine (core) | :8771 | moonlight-platform.service | ✅ always |
| ASR (Parakeet-Unified) | :8765/:8766 | parakeet-asr.service | ✅ always resident |
| TTS Quality (GPT-SoVITS) | :9880 | moonlight-tts.service | ✅ both voices FP16 |
| TTS Fast (Kokoro CPU) | :9881 | kokoro-tts | ✅ always (0 VRAM) |
| LLM Router (OmniRouter) | :20128 | omniroute.service | ✅ cloud proxy |
| Local LLM (MiniCPM5-1B) | :8081 | starlight-llm.service | ✅ llama.cpp, 20 layers GPU |
| Discovery Beacon (UDP) | :8773 | engine thread | ✅ broadcast |
| RVC (planned) | :9882 | rvc-tts.service | ⏳ pending |

## 🎙️ Stage 1 — Audio Capture (CPU, 0 VRAM)

- PipeWire `device=None` at native rate (44.1kHz, 2ch), internal resample → 16kHz mono
- Float32 → int16 via ×32767, chunk 1280 samples (~80ms)
- RMS meter exposes `last_chunk_rms` at `/debug/wake`
- Mic gain: 56% via `fix-mic-gain.service`
- FIXES: was ALSA hw:0,0 direct (bypassed PipeWire); was forced 16kHz on stream (crashed Invalid sample rate) → now capture native + resample in Python

## 🔔 Stage 2 — Wake Word (CPU, 0 VRAM)

- `moonlight_v1.onnx` (14.7KB, 53 recordings, val ~0.984, live 0.95) → persona moonlight
- `zero_two_v1.onnx` (14.7KB, 50 recordings, val 0.984, live 0.84-0.94) → persona zero_two
- Threshold 0.3, cooldown 2.0s
- **CRITICAL FIX (int16 scaling):** OpenWakeWord expects int16 PCM; feeding float32 gave score 0.009. Fix:
  ```python
  chunk_i16 = (np.clip(chunk, -1.0, 1.0) * 32767).astype(np.int16)
  pred = self._model.predict(chunk_i16)
  ```
- Latency ~5ms/chunk. Wake → instant ack: "haan" (moonlight) / "heh" (zero_two)

## 🔐 Stage 3 — Speaker Verification (CPU, 0 VRAM)

- SpeechBrain ECAPA-TDNN (spkrec-ecapa-voxceleb), 192-dim embedding, CPU
- Enrolled: data/biometrics/starlight_embedding.pt (from pankaj-voice.m4a 62.6s)
- Cosine sim, threshold 0.55 (self-test 0.9845, live 0.86)
- Latency ~420-620ms. Reject → play "I don't recognize you"

## 🎧 Stage 4 — Streaming ASR (GPU, ~1320MB)

- Parakeet-Unified EN 0.6B (FP16, cuda:0), en-US — Tier A streaming
  (2026-09-06, commit 60d0b9a): sliding-window partials, full-buffer final
- WS ws://127.0.0.1:8765/ws, PCM16 mono 16k chunks → `{"partial":...}` /
  `{"final":...}`; VAD silence → `{"type":"end"}` → final in **<0.3s**
- Server: engines/asr/parakeet_asr_server.py (systemd parakeet-asr.service);
  venv "Data Storage/MOONLIGHT V2/.venv"
- Admin HTTP :8766 — `/health`, `/admin/state`, `/admin/load|unload|abort`
- `ASR_STREAMING=on` default; `off` = legacy full-buffer path (tested both)
- **Measured (real-time-paced bench, 2026-09-06):** first partial 0.8s,
  partial cadence ~1.2s steady, end→final 0.24s on 8s utterance
  (legacy 0.51–7.76s). Transcripts identical to offline. RSS flat, VRAM
  +50MiB, 0 restarts.
- **CRITICAL CONSTRAINT:** ASR stays resident ALWAYS. Never unload during conversation — unload+reload causes CUDA inference hang (weights load, next forward pass hangs forever).
- Watchdog: no ASRPartial within 5s of speech → abort + restart parakeet-asr.service; health ping every 10s, 3 misses → restart
- Regression gates: `engines/asr/test_streaming.py` (13/13 session logic),
  `engines/asr/test_server_ws.py` (9/9 both modes, FakeModel, no GPU needed),
  `bench_asr.py` (latency, real-time pacing)

## 🧠 Stage 5 — LLM (Cloud, 0 VRAM)

- OmniRouter → http://localhost:20128/v1, model "Fastest" (auto-picks working provider)
- max_tokens 900, retry-once, streaming SSE only (non-streaming times out)
- Sentence buffer: hits ". " / "? " / "! " with len > 15 chars → flush to TTS immediately
- Personas: Moonlight (calm, warm, poetic) / Zero Two (playful, teasing, "darling", sassy)
- Devanagari handling: note in prompt "user speech may appear in Devanagari — respond in English"
- Latency ~5.6s total, ~2s TTFT

  **LLM war log:** deepseek-v4 over-reasoned (148 reasoning tokens, 0 content) ❌ · gemini cooldown ❌ · llama-8b free 429 ❌ · nemotron-3-nano-omni worked but free tier exhausted ❌ · **"Fastest" alias ✅**

- LOCAL LLM OPTION: MiniCPM5-1B-Q4_K_M.gguf (0.6GB) via `llama-server` :8081, 20 layers GPU offload, flash-attn on — `starlight llm-chat "<msg>"` for CLI test (~2.7s / 151 tokens)

## 🔊 Stage 6 — TTS Dual Engine

### 6A Quality — GPT-SoVITS v2ProPlus (:9880, GPU)
- Persona→voice: moonlight→qiqi, zero_two→mi (Hu Tao)
- Pipeline: ref encoding (HuBERT, cached per voice at /preload) → GPT autoregressive (~50 tok/s speech, speed=1.15, top_k=5, cut0, streaming False) → SoVITS mel (sample_steps=12) → HiFi-GAN vocoder → 32kHz
- Qiqi: QiQi Voice-e50.ckpt + QiQi Voice_e25_s1575.pth (50ep/1575 steps); ref.wav "i forgot my umbrella again"
- Mi: Hu Tao Voice-e50.ckpt + Hu Tao Voice_e25_s5200.pth (50ep/5200); ref.wav "One client, two clients, three clients, four clients"
- VRAM: Qiqi ~1375MB, Mi ~1258MB, both ~2889MB
- Latency: warm 0.5-1.3s/sentence, cold 5-6s, RTF 0.23-0.51
- **FP16 CRITICAL FIX:** was MOONLIGHT_FORCE_FP32=1 in tts_engine.py:225 silently overriding config is_half:true; now MOONLIGHT_FORCE_FP16=1 / MOONLIGHT_FORCE_FP32=0 in systemd env → Qiqi 2643→1375MB (-47%), Mi ~2900→1258MB (-57%)
- **v2ProPlus HARD CONSTRAINT:** streaming=True causes tensor mismatch crash → must use cut0 + streaming=False, sentence-level streaming instead

### 6B Fast — Kokoro-82M (:9881, CPU, 0 VRAM)
- ONNX 82M params (325MB + 28MB voices), 24kHz output
- moonlight/qiqi → af_sky (soft female); zero_two/mi → af_heart (warmer female)
- Latency 659-1279ms/sentence, load 1.4s

### 6C Mode
- quality-stream (default): GPT-SoVITS sentence streaming, 0.5-1.3s/sentence
- fast: Kokoro CPU, 0.7-1.3s/sentence, 0 VRAM
- quality: full paragraph, slowest

## 📡 Stage 7 — Event Bus
Every stage publishes to async Event Bus; clients subscribe WS :8771 or SSE. Complete turn chain (see turn lifecycle below).

## ⏱️ Latency Budget (per turn)

| Stage | Cold | Warm | Target |
|---|---|---|---|
| Wake word | ~5ms | ~5ms | <10ms |
| Ack playback | ~200ms | ~200ms | <300ms |
| Speaker verify | ~1s | ~1s | <1s |
| ASR streaming | ~0.8s first partial / 0.24s final | ~0.8s / ~0.25s | first partial <1.5s, end→final <1s |
| LLM TTFT | ~2s | ~2s | <2s |
| LLM first sentence | ~4s | ~4s | <5s |
| TTS sentence 1 | ~1s | ~0.5s | <1s |
| **First audio out** | **~10s** | **~6-8s** | **<8s** |
| Per subsequent sentence | ~1.3s | ~0.5-1s | <1.5s |
| **Total turn (short)** | **~28s** | **~12-15s** | **<15s** |
| Voice switch qiqi↔mi | ~5s | **<5ms** | <10ms |
| ASR auto-recovery | ~2min | **<5s** | <5s |

## 💾 VRAM Budget (RTX 3050 6GB, total 6144MB, budget 5500MB, margin 644MB)

| Component | VRAM | Status |
|---|---|---|
| ASR Parakeet 0.6B (FP16) | 1322MB | ALWAYS RESIDENT |
| GPT-SoVITS Qiqi (FP16) | 1375MB | ALWAYS RESIDENT |
| GPT-SoVITS Mi (FP16) | 1258MB | ALWAYS RESIDENT |
| Kokoro-82M (CPU) | 0MB | ALWAYS (CPU) |
| ECAPA-TDNN (CPU) | 0MB | ALWAYS (CPU) |
| Wake Word ONNX (CPU) | 0MB | ALWAYS (CPU) |
| LLM (OmniRouter cloud) | 0MB | ALWAYS (cloud) |
| CUDA context overhead | ~150MB | FIXED |
| **TOTAL RESIDENT** | **~4439MB** | ✅ UNDER BUDGET |
| **FREE HEADROOM** | **~1061MB** | for spikes |

Both voices permanently resident. No juggling, no cold loads, <5ms voice hot-swap.

## 🛡️ Self-Healing
- ASR Watchdog: 3 health misses → restart; 5s no-partial → abort+restart+retry
- TTS warm window: 120s idle after turn → unload (VRAM free for games)
- Gaming hook: ResourceModeChanged:gaming → GPU.unload_all(); reload on next wake
- All services Restart=always, RestartSec=3; ASR WatchdogSec=30

## 🔄 Complete Turn Lifecycle (example: "Moonlight, tell me a short story")

```
+0.0s WakeDetected (score 0.95, persona moonlight)
+0.2s Ack "haan", command buffer starts
+2.0s CommandReady (VAD silence)
+2.0s ASR session opens; partials flow live
+4.5s ASRCompleted: "tell me a short story"
+4.5s SpeakerVerifyStart (ECAPA)
+5.5s SpeakerVerified (0.86 ✅)
+5.5s LLMStarted (OmniRouter Fastest, moonlight persona)
+7.5s SentenceReady → TTS queue
+8.5s TTSSentencePlayed (first audio ~8.5s)
+10-12s LLMFinished
+14.0s TTSFinished → TurnComplete → listening
```

## 📊 Performance History

| Metric | Phase 1 | Phase 5 (current) | Target |
|---|---|---|---|
| Total wake→speak | 42.1s | ~28s quality / ~10s fast | <15s |
| TTS synth/sentence | ~24s | 0.5-1.3s | <1s |
| TTS cold load | 5-12s | 0s (warm) | 0s |
| TTS VRAM Qiqi | 2643MB FP32 | 1375MB FP16 | <1.5GB |
| TTS VRAM Mi | ~2900MB FP32 | 1258MB FP16 | <1.5GB |
| Both voices resident | ❌ (7GB) | ✅ 2889MB | ✅ |
| Voice switch | ~5s reload | <5ms pointer | <10ms |
| ASR | 872ms batch | 2.45s streaming | streaming |
| ASR recovery | ~2min manual | <5s auto | <5s |
| LLM | local 0.5B dumb | cloud Fastest smart | cloud |
| Wake word | hey_jarvis/alexa | custom moonlight/zero_two | custom |
| Speaker verify | disabled | ECAPA 0.86 | >0.55 |
| GPU util during TTS | 100% | 100% (only synth) | 100% |
| GPU util during ASR/LLM | 0% | 0% (external) | 0% |

## 🔮 Pending Optimizations
Ref-encoding cache/voice (-0.5 to -1.5s/sentence) · GPT prompt KV-cache reuse (-30-40% GPT time) · sample_steps 16→12→8 A/B · pipeline overlap GPT N+1 ∥ vocoder N (+30% throughput) · phrase cache (0ms common replies) · semantic VAD (kill 1.2s silence wait) · barge-in + AEC · RVC voice transplant (10-30ms) · gsv-tts-lite test

## 🌙 Config (config/master.yaml) — key values
- personas: moonlight (qiqi, wake "moonlight", #C4B5FD, backchannels mm/hai/understood/i_see/haan), zero_two (mi, wake "zero two", #F472B6, backchannels heh/yah/daring/interesting)
- audio: device null, native_rate auto, target 16000, chunk_ms 80, capture_gain 56
- wake: threshold 0.3, cooldown 2.0
- verify: ECAPA, threshold 0.55
- asr: nemotron, ws://127.0.0.1:8765/ws, always_resident, timeout 5s
- llm: cloud / Fastest / max_tokens 900 / retry_once / streaming
- tts: quality-stream, speed 1.15, top_k 5, sample_steps 12, cut0, streaming false, warm 120s, both voices resident
- gpu: budget 5500, total 6144, gaming_hook