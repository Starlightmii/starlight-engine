# starlight-gsv2-ggml (v8.7)

Pure C++20 + `ggml` CUDA/CPU inference engine for GPT-SoVITS `v2ProPlus` (`32 kHz`), with zero Python, PyTorch, or ONNX Runtime at runtime.

## Highlights
- **T2S (`src/t2s_ggml.cpp`)**: `Q8_0` GGUF Transformer with `GGML_CUDA_GRAPHS=ON`, `ggml_set_rows` KV scatter, zero-transpose `ggml_out_prod`, `ggml_graph_set_uid` O(1) CUDA Graph reuse, precomputed sinusoidal PE, and single-sync async CUDA steps (~`1.78 ms/token` on RTX 3050).
- **SoVITS + HiFi-GAN (`src/sovits_ggml.cpp`)**: Mixed `F16/F32` GGUF with polyphase `F16` cuBLAS Tensor Core GEMMs for all 5 `dec.ups.*` layers, `conv1d_fast_n1` zero-copy 1D convs, and fused single-graph `enc_p + GPU z_p + flow + dec` (`~11×` real-time WAV on RTX 3050).
- **G2P & Universal Text Normalization (`src/en_g2p.hpp`)**: CMU lexicon (`SG2P`) + native 256×256 neural OOV GRU (`SGRU`), Markdown/URL/emoji/code sanitization, currency (`$/€/£/₹`), dates/times, units, versions, math operators, and abbreviations.
- **HTTP Server (`src/starlight_tts_ggml.cpp`)**:
  - `POST /synthesize`, `/say`, `/tts`, `/v1/audio/speech` (OpenAI-compatible WAV/PCM, optional `stream: true`, `task`/`preset`: `chat`, `fast`, `narration`, `news`/`technical`, `expressive`).
  - `POST /synthesize_stream` (`O(N)` sliding-window PCM16 streaming, `TCP_NODELAY`, `~65 ms` TTFA).
  - `POST /voices/load` (hot-load newly trained voices without restarting the daemon).
  - `GET /health`, `GET /voices`, `GET /metrics`, `GET /playing`, `POST /g2p`, `POST /warmup`, `POST /cache/clear`.
- **Voice Training (`training/train_new_voice.py`)**: End-to-end prep → ASR → reference selection → local RTX 3050 6 GB / Colab GPT-SoVITS v2ProPlus training → automatic `scripts/prep_voice_assets.sh` native GGUF packing.

## Build (Arch Linux + CUDA SM 8.6)
```bash
./scripts/build_arch_cuda.sh
```
