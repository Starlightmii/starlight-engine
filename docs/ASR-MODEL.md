# Starlight ASR Model — Parakeet Unified EN 0.6B

Current production ASR for the Starlight voice loop. Last verified 2026-10-16
(service running, health OK, streaming on).

## Identity

| Field | Value |
|---|---|
| Model | NVIDIA Parakeet Unified EN 0.6B (`nvidia/parakeet-unified-en-0.6b`) |
| Language | English only |
| Task | Speech-to-text, joint offline + streaming transducer (RNNT) |
| Offline WER | 5.91% (EN, per `engines/asr/RESEARCH_streaming.md`) |
| Params | ~0.6B |
| License/source | NVIDIA, Hugging Face hub |

## On-disk artifact

| Field | Value |
|---|---|
| Path | `/opt/starlight-venvs/models/parakeet-unified-en-0.6b/parakeet-unified-en-0.6b.nemo` |
| Size | 2,474,055,680 bytes (2.30 GiB), mtime 2026-08-30 |
| Format | `.nemo` = POSIX tar |
| sha256 | `ec23ed9150c8fde49072c3e2d61678ab903dbcef389d658db833420cbc1da35b` |
| Tar contents | `model_config.yaml`, `model_weights.ckpt`, `28f042…_vocab.txt`, `c9e35c…_tokenizer.model` (BPE), `aa68b9…_tokenizer.vocab` |

## Architecture (from `model_config.yaml`)

- **Preprocessor** — AudioToMelSpectrogramPreprocessor: 16 kHz, 128 mel bins,
  25 ms window / 10 ms stride, Hann, n_fft 512, per-feature normalization.
- **Encoder** — ConformerEncoder (FastConformer family):
  - 24 layers, d_model 1024, 8 heads, FF expansion ×4
  - `rel_pos` self-attention, `xscaling` true, untied biases
  - `dw_striding` subsampling, factor 8 (conv channels 256)
  - conv kernel 9, DCC conv context
  - `att_context_style: chunked_limited_with_rc`, chunk length 70 frames
  - supported right-context lookaheads: 1 / 2 / 7 / 13 frames
    ≈ **80 / 160 / 560 / 1040 ms** streaming latencies
  - full-context size (-1, -1) for offline mode
- **Decoder** — RNNT prediction network: 640 hidden, 2 LSTM layers,
  vocab 1024 (BPE), `blank_as_pad` true.
- **Joint** — RNNT joint: 640 hidden, ReLU, d_model 1024, 1024 classes.

## Runtime & serving

| Field | Value |
|---|---|
| Runtime | NeMo `3.1.0+0f378e9d8`, torch `2.12.1+cu130` |
| Venv | `/opt/starlight-venvs/parakeet-asr/` (Python 3.11) |
| Server | `engines/asr/parakeet_asr_server.py` (GPU FP16, CPU FP32 fallback) |
| systemd unit | `services/parakeet-asr.service` (+ drop-in `tts-off.conf`) |
| Service env | `TMPDIR=/home/starlight/tmp`, `HF_HUB_OFFLINE=1`, `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`, `ASR_STREAMING=on` (default) |
| Memory caps | `MemoryHigh=10G`, `MemoryMax=12G` |
| VRAM gate | waits for `ASR_MIN_FREE_MIB=1700` free, up to `ASR_VRAM_WAIT_S=600`, then loads |
| GPU usage | ~1.3 GiB fp16 resident on RTX 3050 6 GB |

### Endpoints

| Endpoint | Purpose |
|---|---|
| WS `ws://127.0.0.1:8765/ws` | PCM16 LE chunks in → `{"partial": …}` / `{"final": …}` |
| HTTP `:8766/health` | status, state, model, uptime |
| HTTP `:8766/config` | GET streaming flag; POST `{"streaming": bool}` (F5 toggle) |
| HTTP `:8766/admin/load` `/admin/unload` `/admin/abort` | runtime control |

### Streaming design (Tier A, since 2026-09-05)

- Implemented in `engines/asr/streaming.py` (`StreamingSession`).
- Sliding-window partials: window 10 s, cadence 1.2 s, min 0.5 s audio —
  each partial is a full transcribe of the current buffer window.
- Final = full-buffer transcribe with tail-reuse (skips work when the tail
  is unchanged since the last partial).
- Avoids the legacy per-call temp-WAV + Lhotse dataloader overhead (~1.2 s/call).
- Legacy path (`ASR_STREAMING=off`) still available; pick-up via `run_gpu.sh`
  or `ASR_STREAMING=off` env.

## Measured performance (project bench files)

`engines/asr/bench_results_streaming2.json` (Tier A):

| Metric | Value |
|---|---|
| First partial | 0.8–1.0 s |
| Partial cadence | ~1.2–1.4 s |
| Final latency after speech end | 0.24–0.35 s |
| RTF | < 0.25 |

Pre-Tier-A baseline (`bench_results_baseline2.json`) had final latencies up
to 7.76 s on the same clips — Tier A is the current path.

Independent cross-check 2026-10-16 (paced WS feed, 20 s speech): final 5.41 s
wall, RTF 0.271, peak ~1.2 GiB VRAM — consistent with the bench numbers under
real-time pacing.

## Integration

- `config/master.yaml`: `providers.asr: parakeet_unified`,
  `asr_endpoint: ws://localhost:8765/ws`, fallback `on_asr_wedge: auto_restart`.
- Stack start/stop via `starlight on` / `starlight off` (systemd user units).
- Replaced the older Nemotron 3.5 ASR server (`starlight_asr_server.py`) —
  same WS/HTTP contract, so voice loop / Pi / viewers were unchanged.
- Related alternatives on disk (not active): `parakeet_asr_server_cpu.py`,
  `/opt/starlight-venvs/models/sherpa-parakeet-*` int8 models,
  `/opt/starlight-venvs/models/zipformer-en-20M`.

## Current live state (2026-10-16 11:45)

- PID 69519, up since 11:12:36, RSS ~1.4 GB, GPU 1322 MiB.
- `/health` → OK, state `loaded`, model `parakeet-unified-en-0.6b`.
- `/config` → `{"streaming": true}`.

> Note: root `MANIFEST.md` model table still lists the old Nemotron 3.5 ASR —
> update it to point here (`/opt/starlight-venvs/models/parakeet-unified-en-0.6b/`,
> `parakeet-asr.service :8765`).
