# starlight-gsv2-ggml v5 — Local build & evaluation (2026-12-25)

## Artifacts / paths (data disk only, outside repo)
- Source: `/run/media/starlight/Data Storage/starlight-native-build/starlight-gsv2-ggml`
- Build: `/run/media/starlight/Data Storage/starlight-native-build/gsv2-ggml-build`
- Zip: `/home/starlight/Downloads/starlight-gsv2-ggml-v5.zip`

## Build & asset prep
- `cmake -S "$SRC" -B "$BUILD" -DSTARLIGHT_CUDA=ON` +
  `cmake --build "$BUILD" -j"$(nproc)" --target starlight_tts_ggml` → clean (SM 8.6).
- `en_g2p.bin`: 2.61 MB, 123,455 English words.
- `qiqi_ge.bin`: 6,156 bytes (`ge=1024`, `ge_512=512`).
- `qiqi_sovits_mixed.gguf`: 134.30 MB, 519 tensors (301 F32, 218 F16; dropped 98 train/ref tensors).
- Existing `qiqi_t2s_q8_0.gguf` (82 MB) and `qiqi_ref.bin` (982 KB) reused.

### Local fix required
`tools/extract_ge_cache.py` in v5 misparsed the `SREF` layout: it expected
`ver, n_prompt, spec_c, spec_t, sv_dim` as five consecutive u32s, but `sv_dim`
is stored **after** the `refer_spec` block, following `prompt_semantic[n_prompt]`,
`spec_c`, `spec_t`, and `refer_spec`. Corrected to read sequentially
(`ver, n_prompt` → prompt → `spec_c, spec_t` → spec → `sv_dim` → sv), after
which it produced the valid 6.1 KB cache.

## Verification (live `:9880` GSV-Lite 0.4.8 untouched)
- CLI E2E:
  `{"voice":"qiqi","t2s_ms":504.876,"sovits_ms":953.555,"total_ms":1458.43,"tokens":123,"audio_s":5.12,"rtf":0.28485,"wav_bytes":327724}`
  WAV 32 kHz mono PCM16, peak 0.464, RMS 0.0862.
- Granite ASR transcript: `"Hello! Starlight native Sea Engine is online."`
  (homophone on "C++", i.e. essentially exact; quality proxy only).
- HTTP server on isolated `:9881`:
  - `GET /health` → `{"status":"ok","engine":"starlight-gsv2-ggml","backend":"cuda","voices":["qiqi"]}`
  - `GET /voices` → `{"default":"qiqi","voices":[{"name":"qiqi","speed":1,"top_k":8}]}`
  - `POST /synthesize` → 200, `audio/wav`, 327,724 B, 2.64 s HTTP,
    `X-T2S-Ms: 784.9`, `X-SoVITS-Ms: 1850.3`, `X-Audio-Sec: 5.12`, `X-RTF: 0.515`
  - `POST /say` → 200, `audio/wav`, 102,444 B, 0.73 s,
    `X-Audio-Sec: 1.6`, `X-RTF: 0.457`
  - Clean `SIGTERM` exit (code 0).
- **GPU VRAM delta:** baseline 3822 MiB → peak 4311 MiB = **489 MiB** while
  running alongside the full live stack (LLM + GSV-Lite 0.4.8 + ASR).

## Comparison vs live GSV-Lite 0.4.8
| Metric | ggml v5 (qiqi) | GSV-Lite 0.4.8 / earlier baseline |
|---|---|---|
| Extra VRAM | **489 MiB** | ~934 MiB (GSV process); ~1588 MiB (earlier ONNX C++ CUDA hybrid) |
| Synth RTF | **0.285 CLI / 0.457–0.515 HTTP** | ~0.3–0.4 on short phrases, but trailing-silence issue |
| ASR text | essentially exact | "Hello world." only on earlier long sentence test |
| Runtime deps | single binary + ~1.5–2.6 MB G2P + GGUFs | PyTorch + flash-attn + Python venv |

## Limitations
- Tested with QiQi only; Hu Tao assets not yet prepared for v5.
- EN only (no ZH/BERT); no emotion/prepared-PCM/warmup contract parity with
  `engines/tts/lite_server.py` yet.
- Drop-in on `:9880` would require stopping `gsv-lite-tts.service` and updating
  its unit; intentionally not done — live pipeline remains on 0.4.8.
- No listening/ABX test; ASR transcript is a single-sample proxy.
