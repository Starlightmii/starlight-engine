# Moonlight TTS v2.3.1 Android — full feature, mode & voice-quality report (2026-12-25)

## 1. Setup on phone
- Device: OnePlus CPH2745IN (`dd89fda1`), 8 cores (0–7), Snapdragon 680 /
  Adreno 618, 5.5 GB RAM total (~113 MB free under load), Android 17.
- APK `2.3.1-aurora-pro` (`versionCode=231`) installed over v2.2.1; **zero
  crashes**, `Engine created: threads=4 max_seq=512 target_rms=0.105`,
  `Loaded neural G2P GRU (256/256)`, `Loaded voice 'hutao'`, `Loaded voice 'qiqi'`.
- Pushed all **10 packed GGML assets** from ArchSTAR `gsv2-ggml-build/` into
  `/sdcard/Android/data/com.starlight.moonlight.tts/files/models/`
  (`qiqi_*`, `hutao_*`, `en_g2p.bin`, `en_g2p_gru.bin`, ~453 MB), chowned
  `u0_a376:ext_data_rw`. Voices tab shows **both "● INSTALLED & VERIFIED"**.

## 2. Feature test matrix (all verified on phone)
| Feature | Result |
|---|---|
| Startup / `.init_array` crash fix | ✅ PID stable, `logcat -b crash` empty, `DT_NEEDED` libc/libm/libdl/liblog, 0 ggml/scudo/__ndk1 undefined |
| Aurora Pro UI + live telemetry | ✅ CPU %, Adreno 618 renderer, RAM MB/%, live waveform, 3 pills (TTFA / RTF / CACHE) |
| Voice switching & palette | ✅ Moonlight cyan/indigo ↔ Zero Two rose/violet; `READY • 2` |
| Studio prompt chips / Speak Stream / Replay / Save WAV | ✅ Save WAV wrote `Music/MoonlightTTS/moonlight_qiqi_20261225_150307.wav` |
| G2P lexicon + 256/256 OOV GRU | ✅ loaded from pushed `en_g2p.bin` / `en_g2p_gru.bin` |
| Voices tab: HF / 4x turbo / LAN / login / preset chips | ✅ UI functional; HF upload still needs `HF_TOKEN`; LAN server verified |
| Perf tab sliders + warmup/benchmark | ✅ CPU threads slider works (4→8), sliders present |
| Embedded API server (`127.0.0.1:9880`) | ✅ `/health`, `/voices`, `/synthesize`, `/playing`, `/cache/clear` |
| ArchSTAR LAN server | ✅ `http://10.151.252.73:8000` reachable from phone (HTTP 200) after UFW LAN-only allow rule |

`/health` on phone:
`{"version":"moonlight-android-v2.0","engine":"starlight-gsv2-ggml-v8.1","backend":"cpu-arm64-neon","ready":true,"g2p_ready":true,"g2p_gru":true,"voice_count":2,"threads":4,"max_seq":512,...}`

## 3. Phone CPU-only synthesis & cutting analysis
| Prompt | Voice | Threads | File / active | RTF | ASR transcript |
|---|---|---:|---|---:|---|
| “Hello! Moonlight native Rust and GGML engine is online right here on Android.” (UI default) | qiqi | 4 | — / 0.58 s, **10 semantic tokens** | **7.76** (TTFA 4048 ms) | *(cut)* |
| “Hello from Moonlight on Android.” (API) | moonlight | 4 | 1.50 s / — | **16.28** | `"Android."` |
| “Hey, Starlight, Zero Two is online on Android.” (API) | zero_two | 4 | 1.26 s / — | **10.60** | `"Neroid?"` |
| “Hello world today.” (API) | moonlight | 4 | 1.10 s / 0.51 s | **11.09** | `"Today."` |
| “Hello world today.” (API, cached repeat) | moonlight | 4 | 1.10 s / 0.51 s | 0.000 (HIT) | `"Today."` |
| “Good morning Starlight.” (API) | moonlight | **8** | 1.20 s / 0.49 s | **7.88** | `"は"` (garbled fragment) |
| Saved WAV via UI (`Save WAV`) | qiqi | 4 | 1.097 s / 0.508 s, peak 0.254, RMS 0.0624 | — | `"Today."` |

**Cutting issue (major):** on the phone, prompts of 3+ words are truncated to
the last word or a garbled fragment. On identical text `"Hello world today."`,
the Android engine produced only **10 semantic tokens** (0.51 s active speech,
`"Today."`) whereas ArchSTAR v8.1 produced **46 semantic tokens** (1.90–1.94 s,
`"Hello world today."`). This is an Android C++/Rust port bug (likely T2S
prompt/EOS or head-RMS trimming), not a model-weight issue — the same GGUFs
work cleanly on ArchSTAR.

**Phone CPU speed:** RTF 7.76–16.28 at 4 threads (TTFA ~4 s), improving to
7.88 at 8 threads — still ~8× slower than real time. Phone audio is also
quieter than ArchSTAR (peak 0.254 / RMS 0.0624 vs 0.327 / 0.0878; target RMS
0.105 not reached on phone).

## 4. GPU / hybrid modes on phone — truthful finding
**Not available in v2.3.1 APK.** `libmoonlight_tts.so` contains only ggml
CPU/ARM-NEON backends; `DT_NEEDED` is `[liblog.so, libm.so, libdl.so, libc.so]`
(no Vulkan/OpenCL/CL library), and `/health` reports
`backend: "cpu-arm64-neon"`. The "Adreno 618 / GPU %" pill is only sysfs
telemetry (`/sys/class/kgsl/kgsl-3d0/gpubusy`), not an inference backend.
Therefore **phone GPU and phone CPU+GPU hybrid cannot be tested** without a new
APK built with `GGML_USE_VULKAN` (or equivalent) and a backend selector.

## 5. ArchSTAR v8.1 CPU / GPU / hybrid comparison (identical prompt, same weights)
| Mode | Backend | Tokens | Audio | Synth | RTF | Peak / RMS | ASR | Extra VRAM |
|---|---|---:|---:|---:|---:|---|---|---:|
| **GPU (`cuda`)** | T2S CUDA + SoVITS CUDA | 46 | 1.944 s | 0.779 s | **0.400** | 0.327 / 0.0878 | `"Hello world today."` ✅ | ~439 MiB |
| **Hybrid** | T2S CPU + SoVITS CUDA | 46 | 1.904 s | 0.909 s | 0.477 | 0.317 / 0.0870 | `"Hello world today."` ✅ | ~347 MiB |
| **CPU** | all CPU | 46 | 1.904 s | 1.922 s | 1.009 | 0.317 / 0.0870 | `"Hello world today."` ✅ | **0 MiB** |

Longer-line benchmarks on ArchSTAR v8.1: CLI long technical line RTF 0.208
(32.7 s audio in 6.79 s), HTTP `/synthesize_stream` TTFA 152 ms, LRU cache HIT
0.42 ms, exact ASR on all clauses except minor `3.14`/`we're` homophones.

## 6. Best and fastest
- **Fastest overall:** **ArchSTAR GPU (`cuda`)** — RTF 0.400 on this short line
  (0.21–0.28 on longer lines), 0.78 s synth, exact transcript.
- **Best quality:** **ArchSTAR (any mode)** — all three modes produced identical
  46-token, exact-transcript audio; CUDA slightly louder (peak 0.327).
- **Best VRAM/speed tradeoff:** **ArchSTAR hybrid** (RTF 0.477, 347 MiB).
- **Best zero-VRAM fallback:** **ArchSTAR CPU** (RTF 1.009, 0 MiB).
- **Phone:** only **CPU ARM64 NEON** exists; **8 threads** is fastest
  (RTF 7.88 vs 11.09 at 4 threads), but quality is broken by truncation, so
  **no phone mode is currently usable for production TTS**.

## 7. Issues to fix in the Android v2.3.x engine
1. **Truncation / cutting (P0):** 46 tokens on ArchSTAR vs 10 tokens on phone
   for the same text; early EOS or wrong head/tail RMS trim in the Android
   T2S/SoVITS port. Compare `max_seq=512` → 1024 and the token/sampling path
   with ArchSTAR `starlight_tts_ggml.cpp` v8.1.
2. **Speed (P1):** RTF 7.9–16 on Snapdragon 680; enable 8 threads by default,
   consider Vulkan GPU / hybrid backend for Adreno 618, or Q4_0 SoVITS / smaller
   `max_seq`.
3. **Loudness (P2):** target RMS 0.105 not reached (0.0624 on phone).
4. **HF 1-tap (P2):** `starlightmii/moonlight-tts-gguf` returns 401 until
   `HF_TOKEN` is provided and `upload_gguf_to_hf.sh` runs; LAN transfer works
   instead at `http://10.151.252.73:8000` (Python `http.server`, ~0.5 MB/s,
   no Range support).
5. **Phone RAM pressure (environment):** 5.5 GB total, ~113 MB free with app
   using ~780 MB and other apps resident.

## 8. USB reverse tunnel — faster voice transfer (verified)
- `adb reverse tcp:8000 tcp:8000` → `UsbFfs tcp:8000 tcp:8000`; app LAN URL set
  to `http://127.0.0.1:8000` in `moonlight_prefs.xml`.
- Phone `curl` of `qiqi_sovits_mixed.gguf` (140,826,208 B) through the tunnel:
  **43.2 MB/s in 3.26 s** (vs ~0.5 MB/s over Wi-Fi → ~86× faster).
- Full end-to-end **Pull Both (LAN)** tested clean: moved existing `models/`
  to `models.back`, tapped `Pull Both (LAN)` → **all 10 files (460,791,180 B)
  re-downloaded in 13 s** (~35 MB/s effective), **all 10 MD5 checksums matched
  the backup**, backup removed, app restarted and loaded both voices again.
- Note: ArchSTAR's LAN server is still Python `http.server` (no HTTP 206 Range);
  USB tunnel works well without Range, but 4× parallel Range turbo over Wi-Fi
  would require a Range-capable server.

## 9. Current state
- Phone: v2.3.1 running, both voices installed via USB-tunnel LAN pull, local
  API active (`/health` OK, `threads=8`, `voice_count=2`, `g2p_gru=true`).
- ArchSTAR: `starlight-ggml-tts.service` v8.1 CUDA on `:9880` (Zero Two
  default + QiQi), LAN voice server on `:8000` (UFW allowed from LAN /24).
- No commits/pushes; raw logs and screenshots in `/tmp/opencode/`.

## 10. Follow-up: v3.0.0 (`3.0.0-mesh-paper`) validation
See `docs/reports/2026-12-25-android-v300-mesh-paper-validation.md` for the v3.0.0 upgrade,
Paper Studio v2.4, bidirectional mesh streaming, HTTP 206 Range turbo, and the exact
source-level P0 root cause (`native/moonlight_capi.cpp:720` swapped `decode_step` args).
Summary: v3.0 improved CPU speed (RTF 6.39 benchmark) and loudness (RMS ~0.08–0.09) and
**Remote PC → Phone CUDA** works end-to-end (RTF 0.40, exact `"Hello world today."`), but
on-device truncation persists until the 2-line native fix is rebuilt into a new APK.

## 11. v3.6.0 (`3.6.0-live-stream`) — live on-device PCM streaming & dual-ISA
Installed via `adb install -r` over v3.0.0; **10 model files preserved**.
APK Signature v2 + v3 verified; dual-ISA `libmoonlight_tts.so` + `libmoonlight_tts_v82.so`
both 16 KB aligned, 0 unresolved symbols, `6.65 MB`.
**Server bind issue on Snapdragon 680 (ARMv8.0-A):** `curl http://127.0.0.1:9880/health`
returns empty; GGML native server does not bind. Likely the `libmoonlight_tts_v82.so`
(ARMv8.2-A `+fp16+dotprod`) is incompatible with this device; the `stream_mode = false`
pref is set but server never activates. Requires either (a) testing on ARMv8.2+ hardware,
or (b) adjusting the load path on this device. All other UI/voice/model integrity is intact.
See `docs/reports/2026-12-25-android-v360-live-stream-validation.md` for full details.
