# ✦ Model assets

[← Documentation hub](README.md) · [Project home](../README.md) · [Starlightmii on Hugging Face](https://huggingface.co/Starlightmii)

Starlight Engine discovers and uses configurable local or cloud inference endpoints. It does not require one hardcoded LLM. The development configuration has exercised LFM3 1.7B and MiniCPM5 2B GGUF models, Parakeet Unified 0.6B, and GSV-TTS-Lite with Moonlight and Zero Two voices.

## Verified live configuration (2026-12-16)

Production stack measured on the owner's 6 GiB GPU with ASR + TTS + LLM resident concurrently:

- **LLM (:8081)** — llama-dspark (`llama.cpp` PR #31372, commit `6253e3e`) running `model-Paretrix-Nano-27pc.gguf` (Soulfate24/Spark-X2.6-4B-DSpark-Paretrix-GGUF, IQ4_XS, 2,306,870,752 bytes, SHA-256 `e4282204497d59456ad08d77e49cb3cceef642480569711c6770b243056b4bcd`) with draft `dspark-lite32K-Paretrix-Balanced.gguf`; `--spec-type draft-dspark --spec-draft-sampling greedy --spec-draft-n-max 4 --spec-draft-p-min 0`, `-ngl 999 -ngld 999` (100% GPU, no CPU layer offloading), q5_1 KV for target and draft, 8192 context, alias `spark-x2.6-4b`, launched by `engines/llm/run.sh`. Warm decode **96.1 tok/s**, draft acceptance **49.3%** (169/343), peak VRAM **5,209 MiB** for solo 256-token generation and **5,277 MiB** under simultaneous ASR transcription + TTS playback + LLM generation at 8K context.
- **`reasoning_effort` quality** — on a non-trivial coding prompt (iterative Fibonacci): low first-visible-token 4.6 s with an off-by-one bug in the generated code; high 7.1 s (+58% reasoning) with correct code. Trivial arithmetic (`17*19+3=326`) at both efforts is correct.
- **Background reasoning** — cooperative foreground preemption handoff 15 ms (<200 ms budget); `high`-effort background job completed in 21.0 s on Nano/DSpark vs 48.5 s on the previous Q4_K_M target, without blocking foreground voice replies.
- **Prompt / KV prefix cache** — live universal prompt 2,495 tokens (system prefix byte-identical across turns, dynamic notes appended last); multi-turn cache hits `cache_n=2,494→2,517` tokens on the previous target and 365→380 on Nano. Exact-prior `reasoning_content` is retained through `spark_context.prior()`.
- **ASR + TTS latency** — `ASR_SMART_ENDPOINT=1` with first-clause TTS flush (`SentenceBuffer(fast_first_clause=True)`): first-clause time-to-first-audio 1.75 s vs 4.40 s full-sentence (~2.5×).
- **Native AEC** — PipeWire WebRTC echo-cancel sidecar route (`STARLIGHT_EXPERIMENTAL_NATIVE_AEC=1` in voice + TTS services): ~39 dB tone suppression on the cleaned source, correlation ≈ 0 during playback, barge-in `paplay` stop 9.1 ms. Idle listen-all additionally requires ~400 ms of sustained speech above an adaptive ambient RMS floor, so steady room noise does not open turns, while the 800 ms pre-roll preserves the first word.

LFM3/MiniCPM5 above are historical development configurations, not the active default. Active default: `config/master.yaml` `llm_model: spark-x2.6-4b`. Keep `/usr/bin/llama-server` untouched; large weights live on Data Storage with symlinks under `/opt/starlight-venvs/models/`.

## Model hub

**Project account:** [Starlightmii](https://huggingface.co/Starlightmii)

Model weights and private voice bundles are intentionally outside the engine's Git repository. The project account is the intended discovery point for existing uploaded assets. Repository names, pinned revisions, access permissions, and file metadata must be confirmed through Hugging Face before downloading; this guide does not assume that every required asset is public.

After authenticating locally, inspect the account's model repositories:

    python -c 'from huggingface_hub import HfApi; print("\n".join(m.id for m in HfApi().list_models(author="Starlightmii")))'

Use the exact repository ID and revision shown by the authenticated model page/API. Do not substitute unverified model names or download another copy of assets already provisioned locally.

## Explicit Hugging Face retrieval

Install `huggingface_hub` in a separate, prepared environment. Authenticate with the official CLI (`hf auth login`), or use an already configured `HF_TOKEN` environment variable. Never paste credentials into source files. A read-access credential is enough for model retrieval; source publication requires a credential with the appropriate write access.

```sh
# Metadata / capacity review, no asset downloads.
python scripts/fetch-model-assets.py \
  --repo OWNER/MODEL_REPO \
  --revision FULL_40_CHARACTER_COMMIT \
  --file path/to/model.gguf \
  --dest /absolute/model-directory

# Use --apply only after reviewing the plan.
python scripts/fetch-model-assets.py \
  --repo OWNER/MODEL_REPO \
  --revision FULL_40_CHARACTER_COMMIT \
  --file path/to/model.gguf \
  --dest /absolute/model-directory --apply
```

The helper reads file metadata at a pinned commit, checks disk capacity, downloads only named files, and validates recorded size plus LFS SHA-256 where available. It does not replace a mismatched existing destination. The output paths are supplied to install-local.py. Source-only project publication uses scripts/publish-hf-source.py; it does not reupload model weights.

## Provisioned voice bundle

The full service installer expects the GSV shared asset directories chinese-hubert-base, g2p, and sv, plus these voice assets:

```text
GPT_SoVITS/GPT_weights_v2/qiqi_web-e50.ckpt
GPT_SoVITS/GPT_weights_v2/hu_tao_web-e50.ckpt
GPT_SoVITS/SoVITS_weights_v2/qiqi_web_e25_s175.pth
GPT_SoVITS/SoVITS_weights_v2/hu_tao_web_e25_s475.pth
qiqi_tts/ref_audio/ref.wav
mi_tts/ref_audio/ref.wav
```

Use authorized compatible checkpoints and reference recordings. Third-party rights, training data, model licenses, and voice permissions remain separate from the engine source.

## Hardware notes

The engine was developed with a 6 GiB NVIDIA GPU. Model memory plus KV cache, ASR, TTS, driver overhead, and desktop applications must fit concurrently. Start with a conservative context size and verify actual peak memory. Do not infer compatibility from GGUF file size alone.

To mirror the published source from a working installation with local configuration changes, pass the exact reviewed GitHub commit to scripts/publish-hf-source.py --revision COMMIT_SHA --apply. The mirror archives only that committed tree, never the uncommitted workspace.
