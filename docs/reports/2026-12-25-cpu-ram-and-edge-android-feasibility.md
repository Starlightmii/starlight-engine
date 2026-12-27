# CPU RAM footprint & edge/Android feasibility — ggml v8.1 (2026-12-25)

## Measured CPU RAM (x86_64 host, QiQi voice, GRU 256/256)
Peak RSS = **~656 MiB**, essentially independent of thread count (1→12 threads):

| Threads | Peak RSS | Wall / synth | Audio | RTF | CPU-s / audio-s |
|---:|---:|---:|---:|---:|---:|
| 1 | 656.1 MiB | 17.37 / 17.14 s | 5.67 s | 3.021 | 3.05 |
| 2 | 656.1 MiB | 9.49 / 9.26 s | 5.67 s | 1.632 | 3.19 |
| 4 | 656.1 MiB | 5.56 / 5.33 s | 5.67 s | **0.939** | 3.45 |
| 6 | 656.4 MiB | 5.31 / 5.06 s | 5.67 s | **0.892** | 4.57 |
| 8 | 656.7 MiB | 5.53 / 5.29 s | 5.67 s | 0.933 | 5.74 |
| 12 | 657.0 MiB | 5.27 / 5.04 s | 5.67 s | 0.888 | 7.67 |

- **On-model assets on disk:** 223 MB total (`qiqi_sovits_mixed.gguf` 134 MB,
  `qiqi_t2s_q8_0.gguf` 82 MB, `en_g2p.bin` 2.7 MB, `en_g2p_gru.bin` 3.2 MB,
  `qiqi_ref.bin` 982 KB, `qiqi_ge.bin` 6 KB).
- **Runtime scratch:** ~430 MiB above model files (ggml compute graph/workspace,
  `--max-seq 1024` default); scales weakly with sequence length, not threads.
- Live CUDA service RSS for comparison: ~461 MiB (`MemoryCurrent=483332096`),
  ~397–481 MiB extra VRAM.

## ARM64 / Android portability (actually compiled here)
- Cross-compiled with installed `aarch64-linux-gnu-g++`,
  `-DSTARLIGHT_CUDA=OFF`: **clean build, zero errors**, including ggml's ARM
  NEON quant/repack kernels (`arch/arm/quants.c`, `repack.cpp`).
- Output: `gsv2-ggml-arm64-build/starlight_tts_ggml` — ELF 64-bit ARM aarch64,
  305 KB; `libggml*.so` ~1 MB; **total deploy footprint ~225 MB** with QiQi
  assets.
- No Android NDK/SDK installed, so no APK/JNI wrapper was built, and the ARM64
  binary was **not executed** on ARM hardware here — only compiled.

## Edge/Android feasibility (honest estimates, not measured on target)
- **RAM requirement:** ~660 MiB peak process + OS/other apps → practical minimum
  **~2 GB RAM device**, comfortable on **3–4 GB+ Android phones**, Raspberry Pi
  4 (4/8 GB), Pi 5 (8 GB), or similar ARM SBCs. A 2 GB Android device or
  1–2 GB SBC will likely OOM under load.
- **Compute:** ~3.05 core-seconds per second of audio at 1 thread, ~3.45 at
  4 threads on this x86 host. ARM Cortex-A76/A78-class cores are typically
  comparable per-core to desktop x86 for integer/FP32 ggml kernels, so a
  4-core modern phone or Pi 5 should approach **near-real-time (RTF ~1–2)**;
  older 4-core A55-class SBCs likely **RTF ~2–4** (usable for offline/short
  phrases, not live conversation). No ARM timing was measured here.
- **Power estimate (derived, not measured):** ~3–4 core-s/audio-s × ~1–3 W per
  active mobile ARM core ≈ **3–12 W during synthesis**; short phrases cost a
  few joules each. For always-on live conversation this is significant battery
  draw — GPU/NPU or a smaller model would be needed for continuous use.
- **Android integration path:** compile with Android NDK (arm64-v8a) and call
  the C++ binary via JNI or run it under Termux; no Python/PyTorch needed,
  but a 223 MB asset bundle must be shipped or fetched on first run.
- **Best edge config:** `--device cpu --threads 4 --max-seq 1024` (or 6 threads
  if battery/thermals allow); drop `--g2p-gru` to save 3.2 MB if needed (minor
  OOV quality tradeoff).

## Limitations
- All RAM/RTF numbers are from this x86_64 host with QiQi; Hu Tao assets
  unavailable (corrupt `.pth`), ZH unsupported.
- ARM64 binary compiled but not benchmarked on real ARM/Android hardware;
  power figures are analytical estimates from CPU core-seconds.
