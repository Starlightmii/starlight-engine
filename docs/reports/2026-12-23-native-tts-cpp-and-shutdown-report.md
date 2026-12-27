# Native C++ GPT-SoVITS TTS Research & Session Shutdown — Report

Date: 2026-12-23
Author: OpenCode agent
Status: Research complete for phase; NOT wired into production.

## 1. Objective

Evaluate a native C++20 GPT-SoVITS v2ProPlus TTS engine as a potential
replacement for Python GSV-Lite, using the same checkpoints
(`qiqi/moonlight`, `hu_tao/zero_two`) on the same GPU with lower VRAM,
equal-or-better quality, and comparable speed. Research only; live pipeline
to remain untouched.

## 2. What was built (research prototype, outside repo)

Location at time of work: `/tmp/opencode/tts-cpp-work/`
(now removed — see §6; models and exporter clone persist on the data disk).

- Single C++20 binary (`starlight-tts-cpp`) using system ONNX Runtime 1.32
  (no PyTorch, no Python runtime for inference).
- Full 8-stage pipeline: `ssl → vq_encoder → gpt_encoder → gpt_step KV loop →
  spectrogram + sv_embedding → sovits`, with:
  - English frontend (generated 732-symbol table + CMU dict), bit-exact
    phones/IDs vs Python GPT-SoVITS on 5 test sentences.
  - KV-cache OrtValue ping-pong with IOBinding pre-bound output buffers.
  - Lazy single-voice CLI loading, `--only-voice` server mode,
    `--gpu-mem-mib`, `--threads`, `--sovits-cpu` hybrid placement.
  - Lite-compatible HTTP (`/health`, `/voices`, `/synthesize`) and CLI mode.
  - CUDA arena fix: `arena_extend_strategy = kSameAsRequested` (required to
    avoid deterministic 49 MB allocation failures in the GPT graph).
- Model exports (persist on data disk):
  - `models/tts_qiqi/{onnx_fp32, onnx_fp16, onnx_fp16all}`
  - `models/tts_hutao/{onnx_fp32, onnx_fp16, onnx_fp16all}`
  - `onnx_fp16all` = true full FP16, ~899 MB/voice (vs 1.8 GB fp32),
    produced by patched `onnx_to_fp16_full.py`.
  - BERT export skipped (`--skip-bert`): English BERT features are zeros in
    the reference; not needed for EN.

## 3. Measured results (Granite ASR round-trip)

| Mode | Synth time | Audio | Peak VRAM | Transcript |
|---|---|---|---|---|
| Live GSV-Lite (GPU fp16) | 3.57 s HTTP total | 9.75 s file (speech ~1.9 s + trailing silence) | 934 MiB | "Hello world." only |
| C++ CPU fp32 (optimized) | 6.3 s (RTF 1.42) | 4.44 s | 0 MiB | Exact full sentence |
| C++ CUDA hybrid FP16-all (qiqi) | 6.8 s (RTF 1.08) | 6.28 s | 1588 MiB | Exact |
| C++ CUDA hybrid FP16-all (zero_two) | 4.3 s (RTF 1.15) | 3.72 s | 1564 MiB | Exact |
| C++ HTTP CUDA (`--only-voice hutao`) | 3.98 s HTTP total | — | — | Exact |

Optimization history: KV-cache ping-pong cut CPU FP32 synth from ~25.5 s to
~6.3 s; IOBinding stopped CUDA arena churn.

## 4. Verdict vs GSV-Lite

- **Quality:** tie by construction (same weights; exact transcripts for both
  voices in FP16-all; exact frontend parity on EN tests). GSV still ahead on
  hard text (neural OOV/phoneme edge cases, ZH).
- **VRAM:** CPU mode wins outright (0 MiB, RTF 1.42). CUDA hybrid is heavier
  than GSV-Lite (1.6 GB vs 934 MiB). Both voices resident on CUDA alongside
  the live stack did not fit in the 6 GB GPU (5817 MiB used; qiqi preload
  failed gracefully, hutao served).
- **Speed:** GSV-Lite still faster end-to-end (GPU-resident, streaming). C++
  CPU is a credible zero-VRAM fallback; CUDA hybrid is near-real-time.
- **Deployment:** C++ wins (one binary + system ORT, no torch venv); loses on
  features (no streaming `/say`, emotion/prepared-PCM, ZH/BERT).

**Conclusion:** idea works and quality is proven equal on tests, but not yet
better than GSV-Lite on this 6 GB GPU. A true replacement would need GSV-Lite
retired first (freeing 934 MiB), both voices fit on CUDA, and streaming +
frontend gaps closed.

## 5. Other completed work in this session (in repo, uncommitted)

- Phase 5 J.A.R.V.I.S. unification and tests (voice suite 2654 passed,
  24 skipped; TUI4 416 passed).
- Granite CPU ASR fully integrated and deployed; ASR degradation fix in
  `engines/asr_service/server.py` + `granite_engine.py` (ASR tests 28 passed).
- Working tree has ~158 uncommitted changed/untracked entries; no commits
  or pushes were made. Research files were outside the repo.

## 6. Session shutdown & current machine state (observed 2026-12-23 01:09 IST)

On 2026-12-21 the full Starlight stack and GSV-Lite were stopped
(`starlight-voice-loop`, `starlight-llm`, `starlight-asr`, `starlight-engine`,
`starlight-holo`, `starlight-discovery-beacon`, `gsv-lite-tts`), freeing GPU
to 11 MiB used and RAM from 7.8 GiB to 6.0 GiB used. A runtime mask for
`gsv-lite-tts` was attempted but this systemd setup ignored it (LoadState
stayed `loaded`); the runtime symlink was removed. `starlight-llm` has a
reverse dependency that auto-restarts `gsv-lite-tts`.

After the machine/user session restarted on 2026-12-22 ~21:58 IST:

- `gsv-lite-tts.service` is **active again** (PID 74669, started by login
  target, ~1.4 GB memory, GPU ~889 MiB used / 4937 MiB free).
- All other Starlight units (`voice-loop`, `llm`, `asr`, `engine`, `holo`,
  `discovery-beacon`) are **inactive**.
- RAM: 13 GiB used of 23 GiB; 9 GiB available.
- `/tmp/opencode/tts-cpp-work/` (C++ source, binary, test scripts, README,
  WAV outputs) **did not survive the restart** and is gone. Surviving on the
  data disk: `starlight-native-build/{models/tts_qiqi, models/tts_hutao,
  AnifLive-TTS, fp16-venv, pretrained_models, cache}` (~9.7 GB of models).
- Remaining timers include `starlight-asr-nightly-restart.timer` (fires
  04:00; ASR is stopped).

## 7. Known limitations

- No listening/ABX test; ASR transcript is a proxy. GSV-Lite trailing silence
  and C++ exact transcript are single-sample observations.
- CUDA full (non-hybrid) mode was not validated due to VRAM limits.
- No ZH/BERT support, no streaming endpoint, no emotion/prepared-PCM parity.
- Runtime mask not effective in this systemd environment; persistent
  `disable` (reversible) would be needed for a hard no-autostart guarantee.
- Canvas GUI still blocked by missing Arch packages
  `gtk4-layer-shell` and `webkitgtk-6.0`.

## 8. Next steps (if resumed)

1. Recreate `/tmp/opencode/tts-cpp-work/` source (or recover from session
   transcript) if continuing C++ work; models remain on data disk.
2. Decide whether to stop/disable `gsv-lite-tts` again for this session.
3. For production consideration: retire GSV-Lite first, then re-measure
   both-voice CUDA residency; add streaming `/say` and ZH/BERT if needed.
4. Keep changes uncommitted until owner review; run full test suite before
   any commit.
