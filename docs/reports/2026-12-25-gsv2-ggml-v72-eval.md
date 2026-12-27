# starlight-gsv2-ggml v7.2 — Local build & evaluation (2026-12-25)

## Build & assets
- Unpacked `/home/starlight/Downloads/starlight-gsv2-ggml-v7.2.zip` over
  `/run/media/starlight/Data Storage/starlight-native-build/starlight-gsv2-ggml`.
- All four C++20 targets rebuilt cleanly (`t2s_ggml`, `sovits_ggml`,
  `sovits_vocoder_ggml`, `starlight_tts_ggml`); no warnings from our build.
- `en_g2p_gru.bin` exported from official PyPI `g2p_en-2.1.0`
  `checkpoint20.npz`: **3,261.3 KB, SGRU v2, n_g=29, n_p=74, emb_dim=256,
  hid_dim=256** (v7.2 fixed the earlier 64/128 dimension mismatch).
- `prep_voice_assets.sh` fixed upstream: `extract_ref_cache.py` now accepts
  `--sovits-pth` + `--models-dir` as well as `--onnx-dir`.
- Existing QiQi assets reused (`en_g2p.bin`, `qiqi_t2s_q8_0.gguf`,
  `qiqi_sovits_mixed.gguf`, `qiqi_ref.bin`, `qiqi_ge.bin`).

## Verification (live `:9880` GSV-Lite 0.4.8 untouched)
- CLI E2E with `--g2p-gru` + `--ref-profile qiqi:warm:...` + Unicode
  (`It’s`, `…`): `loaded neural OOV G2P GRU (256/256)`, 9.45 s audio in
  2.61 s (**RTF 0.276**); Granite ASR
  `"Hello! It's Starlight's native C+ plus engine, handling 3. point1 for percent in C sharp."`
  — curly quotes/ellipsis decoded properly, no `"u2019"` artifact.
- HTTP `:9881` (`--g2p-gru --warmup --ref-profile`):
  - `GET /health?verbose=1` → `version=v7.2`, `g2p_gru=true`,
    `g2p_gru_dims=[256,256]`, `backend=cuda`, `voices=["qiqi"]`
  - `GET /voices` → `emotions:["warm","default"]`
  - `POST /warmup` → 200, `warmup_ms: 177.5`
  - JSON-injection trap (`"stream": true, "format": "pcm"` inside `"text"`,
    `\u2019` / `\u2026` escapes, `"emotion":"warm"`): returned **audio/wav**
    (`RIFF`, 639,532 B, **RTF 0.216**) — flags were not hijacked, ASR
    `"Hello! It's Starlight's engine. Stream true format, p.c.m."`
  - `POST /synthesize` (`"format":"pcm"`) → 200, `audio/pcm; rate=32000;
    channels=1; format=s16le`, RTF 0.229
  - `POST /synthesize_stream` → 200, `Transfer-Encoding: chunked`,
    346,398 bytes (5.41 s PCM16), ASR `"Hello, Starlight Native C+ Plus engine is online."`
  - `GET /nope` → 404, malformed JSON → 400, clean `SIGTERM` exit (0)
- **Extra GPU VRAM:** baseline 3826 MiB → peak 4265 MiB = **439 MiB**
  alongside the full live stack (same as v7; GSV-Lite 0.4.8 ~934 MiB).

## Caveats
- With the neural GRU OOV enabled, `C++` / `3.14` transcribed slightly worse
  (`"C+ plus"`, `"3. point1"`) than the v7 CMU-lexicon-only run
  (`"C++ plus"`, `"3.1 for percent"`); still intelligible, but worth noting.
- Hu Tao SoVITS `.pth` remains corrupt (`unpickling stack underflow`), so
  Hu Tao E2E is still unverified locally.
- Not swapped into `:9880`; live GSV-Lite 0.4.8 remains healthy. No
  listening/ABX test — ASR text is a single-sample proxy.
