# Moonlight TTS v3.0.0 (`3.0.0-mesh-paper`) — on-device validation, mesh streaming & P0 root-cause report (2026-12-25)

Device: OnePlus CPH2745IN (`dd89fda1`), Snapdragon 680 / Adreno 618, 8 cores, 5.5 GB RAM, Android 17.
Reference engine: ArchSTAR `starlight-ggml-tts.service` v8.1 CUDA on `127.0.0.1:9880`, same 10 GGUF/BIN assets.

## 1. Install & integrity
- Upgraded `2.3.1-aurora-pro` (`versionCode=231`) → `3.0.0-mesh-paper` (`versionCode=300`) with
  `adb install -r`; all 10 pushed model files (440 MB) stayed intact; `logcat -b crash` empty.
- APK Signature Scheme v2 + v3 verified (`apksigner verify`), `libmoonlight_tts.so` 2.39 MB,
  16 KB `LOAD` alignment / `ZIP_STORED`, `DT_NEEDED` only `liblog/libm/libdl/libc` → still
  **CPU ARM64 NEON only** (no Adreno Vulkan/OpenCL).
- Startup: `Engine created: threads=8 max_seq=512 target_rms=0.105`, G2P GRU 256/256, both
  `qiqi` + `hutao` loaded. Paper Studio v2.4 warm archival paper/ink UI verified.

## 2. What v3.0 actually fixed / added (verified)
| Change | Claim | Real-device result |
|---|---|---|
| Default 8 threads on 8-core ARM64 | faster CPU | ✅ `threads=8` on startup; benchmark RTF **6.39**, TTFA **3052 ms** (v2.3.1 @4T: RTF 7.76, TTFA 4048 ms; @8T: RTF 7.88) |
| Single-pass SoVITS for `/synthesize` | ~50% speedup | ✅ API RTF **6.75–11.37** vs v2.3.1 **7.88–16.28** on comparable prompts |
| Loudness normalization (gain ≤4×, tanh knee) | reach RMS 0.105 | ✅ partial: API active RMS **0.0798–0.0921** (v2.3.1 0.0624; ArchSTAR 0.0870–0.0905); short truncated clips still measure 0.0551 due to trailing silence |
| P0 truncation "fixed" via ref-free BOS `{0}` | 46→full tokens | ❌ **still broken** — see §3 |
| Paper Studio v2.4 + Engine Source toggle | Remote PC / Phone | ✅ verified end-to-end with ArchSTAR CUDA |
| Bidirectional Mesh API | phone LAN + remote | ✅ verified both directions |
| Range-enabled `serve_lan_voices.sh` (HTTP 206) | 4× parallel turbo | ✅ verified on PC/USB tunnel |

## 3. P0 truncation: still present — exact source-level root cause
Same prompt, same GGUFs, phone v3.0 on-device vs ArchSTAR v8.1:

| Prompt | Phone v3.0 (on-device, 8T) | ArchSTAR v8.1 (same weights) |
|---|---|---|
| `"Hello world today."` (API) | 0.608 s / active 0.342 s, ASR **`"Hi."`**; UI Save WAV 1.081 s / active 0.342 s, ASR **`"Hi."`** | 1.904 s / 46 tokens, ASR **`"Hello world today."`** |
| `"Good morning Starlight."` | 1.006 s / active 0.737 s, ASR **`"前"`** | 1.916 s / 44 tokens, ASR **`"Good morning, Starlight."`** |
| `"Hello from Moonlight on Android."` | 1.420 s / active 1.151 s, ASR **`<|nospeech|>`** | 3.224 s / 80 tokens, ASR `"Hello from moonlight on in."` |
| `"Hey, Starlight, Zero Two is online on Android."` | 0.580 s / active 0.355 s, ASR **`"Oh."`** | (ArchSTAR verified exact on other lines) |

**Root cause found in the v3.0 source zip (`native/moonlight_capi.cpp:720`):**
```cpp
logits = V->t2s.decode_step(tok, kv_pos, audio_pos);   // WRONG ARGUMENT ORDER
```
while `t2s_ggml.cpp:483` defines:
```cpp
std::vector<float> decode_step(int32_t audio_token, int audio_pos, int kv_pos)
```
`audio_pos` drives `add_sin_pe(h_in.data(), audio_pos, D, audio_alpha)` (sinusoidal positional
encoding), whereas `kv_pos` indexes the F16 KV cache and attention mask. Swapping them injects
a ~50–120-step position jump into every token after the first, corrupting the T2S autoregressive
distribution and driving premature EOS / garbage phonemes. ArchSTAR's
`src/starlight_tts_ggml.cpp:414` calls `V.t2s.decode_step(tok, audio_pos, kv_pos)` correctly.

Secondary deltas vs ArchSTAR v8.1:
- `native/moonlight_capi.cpp:564`: `sp.repetition_penalty = 1.35f` vs ArchSTAR `1.2f`
  (`starlight_tts_ggml.cpp:1039`).
- `native/moonlight_capi.cpp:294`: `max_seq = 512` vs ArchSTAR `1024`; `:558` clamps
  `max_tokens` to `max_seq - 64` (448) and `:718` breaks at `max_seq - 1`.
- `native/moonlight_capi.cpp:597–610`: the v3.0 "ref-free BOS `{0}`" change removes the
  misaligned `prompt_semantic`, but cannot compensate for the swapped positional arguments.
- `<voice>_ref.txt` experiment: added exact ref transcripts (`qiqi_ref.txt` /
  `hutao_ref.txt`) → `/synthesize` returned no WAV (T2S prefill with ~120-token
  `prompt_semantic` + `ref_phones` + `target_phones` exceeds `max_seq=512` / stalls).
  Both experimental files were removed; models dir restored to 10 files.

**Minimal patch needed for the next APK build (not applied locally — no NDK/Rust Android target
on this PC):**
```diff
--- a/native/moonlight_capi.cpp
+++ b/native/moonlight_capi.cpp
@@ -564,1 +564,1 @@
-    sp.repetition_penalty = 1.35f;
+    sp.repetition_penalty = 1.2f;
@@ -718,1 +718,1 @@
-            logits = V->t2s.decode_step(tok, kv_pos, audio_pos);
+            logits = V->t2s.decode_step(tok, audio_pos, kv_pos);
```
Optionally raise default `max_seq` 512 → 1024 for long prompts, then rebuild only
`libmoonlight_tts.so` and re-sign with `moonlight-release.jks`.

## 4. Bidirectional Mesh Streaming (verified)
### PC → Phone (Remote PC / Phone in Studio)
- ArchSTAR daemon binds loopback `127.0.0.1:9880`, so Wi-Fi remote URL
  `http://10.151.252.73:9880` failed (`failed to connect ... after 4500ms`).
- Tapped **USB :9880** in the API tab → `remote_url=http://127.0.0.1:9880` with
  `adb reverse tcp:9880 tcp:9880`; **Test Remote /health → `REMOTE ONLINE (6 ms) • cuda • 2 voice(s)`**.
- Toggled **Remote PC / Phone** in Studio → `Streaming from Remote (http://127.0.0.1:9880)...`,
  `TTFA 20 ms / CACHE HIT`; fresh prompt `"Hello world today."` → **TTFA 790 ms, RTF 0.40,
  CACHE MISS**, ArchSTAR `/health` request count 11→12.
- **Save WAV** (`moonlight_qiqi_20261225_154038.wav`): 32 kHz, **1.968 s**, active 1.368 s,
  peak 0.347, RMS 0.0874, ASR **`"Hello world today."`** ✅ exact full-quality CUDA speech on phone.

### Phone → PC / Other phone (Mesh API server)
- **Start Mesh API Server** → `ACTIVE on http://10.151.252.4:9880 (0.0.0.0 LAN)`,
  CORS `/health`, `/voices`, `/synthesize`, `/synthesize_stream`, `/playing`, `/cache/clear`.
- Verified from ArchSTAR PC: `curl http://10.151.252.4:9880/health` →
  `moonlight-android-v3.0`, `cpu-arm64-neon`, `threads=8`, `voice_count=2`, `g2p_gru=true`.

## 5. Range-enabled LAN / USB voice server (verified)
- Replaced old `python3 -m http.server 8000` with v3.0 `serve_lan_voices.sh 8000`
  (ThreadingHTTPServer + `RangeHandler`).
- `GET /qiqi_ref.bin` with `Range: bytes=0-1023` → **HTTP 206 Partial Content**,
  `Accept-Ranges: bytes`, `Content-Range: bytes 0-1023/1004892`, 1024 B exact.
- **4× parallel Range** over USB tunnel (`adb reverse tcp:8000 tcp:8000`) on
  `qiqi_sovits_mixed.gguf` split into four 35,206,552 B chunks: all four HTTP 206,
  140.8 MB total in **3.591 s (~39.2 MB/s effective)** — vs ~0.5 MB/s Wi-Fi.

## 6. Best / fastest verdict
| Rank | Configuration | RTF (short line) | Quality | Notes |
|---|---|---:|---|---|
| **1 — fastest & only accurate on phone** | **Phone Studio → Remote ArchSTAR CUDA** (USB `:9880`) | **0.40** (TTFA 790 ms) | exact `"Hello world today."` | RTX 3050 CUDA, ~1.97 s full audio, Save WAV works |
| 2 | ArchSTAR direct CUDA (v8.1) | 0.400 short / 0.21–0.28 long | exact | 439 MiB VRAM |
| 3 | ArchSTAR hybrid / CPU | 0.477 / 1.009 | exact | 347 MiB / 0 MiB VRAM |
| 4 | Phone on-device ARM64 CPU (v3.0, 8T) | **6.39** benchmark / 6.75–20.16 API/UI | **broken** (swap bug) | no GPU backend; unusable until rebuilt |

Phone GPU and CPU+GPU hybrid remain **unavailable** in v3.0.0 (CPU ARM64 NEON only);
`Adreno 618 / GPU %` pill is sysfs telemetry only.

## 7. Current state
- Phone: v3.0.0-mesh-paper installed, 10 official model files, On-Device ARM64 selected in Studio,
  mesh API server currently stopped, `remote_url=http://127.0.0.1:9880` saved, USB reverse
  tunnels active for `:8000` and `:9880`.
- ArchSTAR: `starlight-ggml-tts.service` v8.1 CUDA on `127.0.0.1:9880`; Range-enabled
  `serve_lan_voices.sh` on `0.0.0.0:8000`.
- No commits/pushes; evidence WAVs and screenshots in `/tmp/opencode/`,
  phone Save WAVs in `/sdcard/Music/MoonlightTTS/`.
