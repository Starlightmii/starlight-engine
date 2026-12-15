# Model assets

Starlight Engine discovers and uses configurable local or cloud inference endpoints. It does not require one hardcoded LLM. The development configuration has exercised LFM3 1.7B and MiniCPM5 2B GGUF models, Parakeet Unified 0.6B, and GSV-TTS-Lite with Moonlight and Zero Two voices.

Large model files and private voice bundles are intentionally outside Git. The earlier project documentation identifies private voice repositories pankajis95/moonlight-tts-qiqi and pankajis95/moonlight-tts-mi; their current availability, permissions, and contents must be checked using an authenticated Hugging Face account. These references are not a verified public model manifest. Use your existing repository or compatible authorized assets.

## Explicit Hugging Face retrieval

Install huggingface_hub in a separate, prepared environment. Authenticate with the official CLI (hf auth login), or use an already configured HF_TOKEN environment variable. Never paste credentials into source files.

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
