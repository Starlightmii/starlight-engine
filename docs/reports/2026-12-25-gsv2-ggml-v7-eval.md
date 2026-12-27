# starlight-gsv2-ggml v7 — Local build & evaluation (2026-12-25)

## Artifacts
- Zip: `/home/starlight/Downloads/starlight-gsv2-ggml-v7.zip`
- Source: `/run/media/starlight/Data Storage/starlight-native-build/starlight-gsv2-ggml`
- Build: `/run/media/starlight/Data Storage/starlight-native-build/gsv2-ggml-build`
- All four targets rebuilt cleanly (`t2s_ggml`, `sovits_ggml`, `sovits_vocoder_ggml`, `starlight_tts_ggml`); zip mtimes predated the v5 binary, so sources were touched before rebuild.

## Assets prepared
- `en_g2p.bin` 2.61 MB (123,449 words in v7 lexicon)
- `qiqi_t2s_q8_0.gguf` 82 MB, `qiqi_sovits_mixed.gguf` 134.3 MB,
  `qiqi_ref.bin` 982 KB, `qiqi_ge.bin` 6.1 KB
- `hutao_t2s_q8_0.gguf` 82 MB, `hutao_ref.bin` 853 KB (SoVITS blocked — see below)

## Verification (live `:9880` GSV-Lite 0.4.8 untouched)
- CLI E2E (long multi-segment text with `3.14`, `C++`, `C#`):
  `{"voice":"qiqi","t2s_ms":806.7,"sovits_ms":2104.9,"total_ms":2911.6,"tokens":299,"segments":2,"audio_s":12.616,"rtf":0.2308}`
  Granite ASR: `"Hello! Starlight Native C++ engine is online. It handles 3.1 for percent and C++ plus C sharp."`
- HTTP `:9881` with `--warmup` and `--ref-profile qiqi:warm:...`:
  - `GET /health` → `{"status":"ok","engine":"starlight-gsv2-ggml","version":"v7","backend":"cuda","sample_rate":32000,"g2p_gru":false,"voices":["qiqi"]}`
  - `GET /voices` → `emotions:["warm","default"]`
  - `POST /warmup` → `warmup_ms: 173.7`
  - `POST /synthesize` (WAV, `emotion:"warm"`) → 200, 5.77 s audio, **RTF 0.223**, ASR exact
  - `POST /synthesize` (`"format":"pcm"`) → 200, `audio/pcm; rate=32000; channels=1; format=s16le`, RTF 0.230
  - `POST /synthesize_stream` (`"stream":true`) → 200, `Transfer-Encoding: chunked`, 178,012 PCM16 samples (5.56 s), ASR exact
  - Clean `SIGTERM` exit (code 0)
- **Extra GPU VRAM:** baseline 3826 MiB → peak 4265 MiB = **439 MiB** alongside the full live stack (v5: 489 MiB; GSV-Lite 0.4.8: ~934 MiB).

## Blockers / caveats (truthful)
1. **`--g2p-gru` unusable as shipped:** `tools/export_g2p_gru.py` and `en_g2p.hpp` expect a 64-dim embedding / 128-dim hidden GRU (`enc_emb 29×64`, `enc_w_ih 384×64`, `enc_w_hh 384×128`), while both the local AnifLive `checkpoint20.npz` and the official PyPI `g2p_en-2.1.0` checkpoint are **256-dim** (`29×256`, `768×256`, `768×256`). No 64/128 checkpoint was found locally; `g2p_gru` left disabled (`false`). CMU lexicon + ARPAbet OOV fallback still produced essentially exact transcripts.
2. **`scripts/prep_voice_assets.sh` mismatch:** step 3 calls `extract_ref_cache.py --sovits-pth`, but v7's `extract_ref_cache.py` still requires `--onnx-dir`. Used manual ONNX-based extraction instead.
3. **Hu Tao SoVITS `.pth` is corrupt:** `~/.hermes/moonlight-tts/GPT_SoVITS/SoVITS_weights_v2/hu_tao_web_e25_s475.pth` fails `torch.load` with `_pickle.UnpicklingError: unpickling stack underflow` (first bytes `30 36 03 04`, not a valid PyTorch archive). `hutao_sovits_mixed.gguf` / `hutao_ge.bin` could not be generated; Hu Tao end-to-end not verified in v7.
4. Not swapped into `:9880` — live GSV-Lite 0.4.8 remains active and healthy. No listening/ABX test; ASR transcripts are single-sample proxies.
