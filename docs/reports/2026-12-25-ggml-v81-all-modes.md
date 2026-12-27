# starlight-gsv2-ggml v8.1 — all-modes verification (2026-12-25)

## Build
- Unpacked `/home/starlight/Downloads/starlight-gsv2-ggml-v8.1.zip` over the
  data-disk source; all four targets (`t2s_ggml`, `sovits_vocoder_ggml`,
  `sovits_ggml`, `starlight_tts_ggml`) rebuilt cleanly with zero warnings.
- Sources touched before rebuild because ZIP mtimes predated our v7.2 binary.

## All device modes (same short line, seed 42, GRU 256/256)
| Mode | CLI total / RTF | HTTP `/health` backends | Extra VRAM | ASR |
|---|---|---|---|---|
| `cuda` | 1.02 s / **0.251** | `t2s=cuda, sovits=cuda` | 481 MiB (CLI) / **397 MiB** (server) | exact |
| `cpu` | 3.90 s / 0.958 | `t2s=cpu, sovits=cpu` | **0 MiB** | exact |
| `hybrid` | 1.52 s / 0.374 | `t2s=cpu, sovits=cuda` | 347 MiB | exact |
| `--t2s-device cpu --sovits-device cuda` | 1.01 s / 0.248 | — | — | exact |
| `--t2s-device cuda --sovits-device cpu` | 0.99 s / 0.243 | — | — | exact |

HTTP `/health` also verified in `cpu` and `hybrid` modes (`synth http=200`,
clean `SIGTERM` 0).

## v8.1 feature verification (`--device cuda --cache-size 64 --warmup`)
- `GET /health?verbose=1` → `version=v8.1`, `mode=cuda`, `max_seq=1024`,
  `threads=6`, `g2p_gru=true`, `[256,256]`, `voices=["qiqi"]`
- `GET /playing` → `{"playing":false,"active_requests":0,"cache_entries":0}`
- **LRU cache** (`"cache":true,"seed":42`): first `X-Cache: MISS` (RTF 0.210),
  second `X-Cache: HIT` (RTF 0, byte-identical WAV), `cache_entries:1`
- `POST /cache/clear` → `{"status":"ok","cache_entries":0}`, `/playing` back to 0
- `POST /synthesize` (`format:"pcm"`, `emotion:"warm"`, Unicode + JSON-injection
  text) → 200 `audio/pcm`, `X-Emotion: warm`
- `POST /synthesize_stream` → 200 `Transfer-Encoding: chunked`,
  **TTFA 152.2 ms** (down from `stream_chunk=25`), 288,012 bytes
- `GET /nope` → 404; `SIGTERM` → exit 0

## Quality / G2P improvement on the long technical line
Same 55-word line as v7.2 (`C++`, `GGML`, `PyTorch`, `3.14`, `it's`, `we're`):
- v8.1: 32.71 s audio in 6.79 s (**RTF 0.208**), active 20.35 s, trailing
  0.256 s, peak 0.474, RMS 0.0827, 0 clipped.
- ASR: `"Good evening. This is Moonlight speaking. The new native engine runs
  on C++ and ggml With no pytorchin, no Python at inference time. It handles
  numbers like 3. point14, Contractions such as it's unwear, And long sentences
  with pauses Without losing the thread, How does this voice sound to you?"`
- Direct improvement over v7.2's `"C plus pleasant Gemimpel With no pitterkin"`
  — technical acronyms now pronounced recognizably. Minor residual issues:
  `"3.14"` → `"3. point14"`, `"we're"` → `"unwear"`, `"PyTorch"` → `"pytorchin"`.
- RMS 0.0827 is slightly below the 0.105 target (soft-knee normalization is
  conservative on this phrase); still 0 clipping.

## Live state
`starlight-ggml-tts.service` upgraded to v8.1 (`--device cuda --cache-size 64
--warmup`) and active on `:9880`; GSV-Lite stopped; GPU 493 MiB used. Boot
config unchanged (GSV-Lite still enabled at login). **Update later the same
day:** Hu Tao's `.pth` was *not* corrupt — it uses GPT-SoVITS's 2-byte `06`
version prefix with `PK` stripped plus pickled `utils.HParams`. After patching
`pack_sovits_gguf.py` and `extract_ge_cache.py` to handle that format (rebuild
`b"PK" + data[2:]`, register `utils` shim, convert `HParams` to plain dict),
`hutao_sovits_mixed.gguf` (134.3 MB, 519 tensors) and `hutao_ge.bin` (6.1 KB)
were built, and Zero Two was verified live on `:9880` (RTF 0.256).
