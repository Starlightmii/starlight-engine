#!/usr/bin/env python3
"""Merge a trained OmniVoice LoRA checkpoint into the base model for deployment.

Unlike merge_lora.py (which only loads adapter_model.safetensors and thus DROPS
the trained modules_to_save audio_embeddings/audio_heads), this loads the FULL
checkpoint state dict (model.safetensors) into a freshly-constructed PeftModel,
then merge_and_unload. This preserves every trained parameter.

Usage:
    python merge_lora_full.py \
        --base /opt/starlight-venvs/models/OmniVoice \
        --checkpoint exp/qiqi_mi_lora/checkpoint-1500 \
        --out /opt/starlight-venvs/models/OmniVoice-qiqi-mi-lora
"""
import argparse
import os
import shutil

import torch


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    from safetensors.torch import load_file
    from peft import PeftModel, get_peft_config
    from omnivoice import OmniVoice

    print(f"Loading base from {args.base} ...", flush=True)
    model = OmniVoice.from_pretrained(args.base, dtype=torch.float16)

    # Build the same LoRA config the trainer used, so the PeftModel structure
    # (target modules + modules_to_save) matches the saved state dict exactly.
    print("Constructing PeftModel from adapter_config.json ...", flush=True)
    import json
    with open(os.path.join(args.checkpoint, "adapter_config.json")) as f:
        acfg = json.load(f)
    from peft import LoraConfig
    lora_cfg = LoraConfig(
        r=acfg.get("r", 16),
        lora_alpha=acfg.get("lora_alpha", 32),
        lora_dropout=acfg.get("lora_dropout", 0.0),
        bias=acfg.get("bias", "none"),
        target_modules=acfg.get("target_modules"),
        modules_to_save=acfg.get("modules_to_save"),
        task_type=None,
    )
    model = PeftModel(model, lora_cfg)

    print(f"Loading FULL state dict from {args.checkpoint}/model.safetensors ...", flush=True)
    state = load_file(os.path.join(args.checkpoint, "model.safetensors"))
    missing, unexpected = model.load_state_dict(state, strict=False)
    print(f"  missing={len(missing)} unexpected={len(unexpected)}", flush=True)
    if missing:
        print("  first missing:", missing[:5], flush=True)
    if unexpected:
        print("  first unexpected:", unexpected[:5], flush=True)

    print("Merging and unloading ...", flush=True)
    model = model.merge_and_unload()

    print(f"Saving merged model to {args.out} ...", flush=True)
    os.makedirs(args.out, exist_ok=True)
    model.save_pretrained(args.out)

    # copy non-weight files the loader needs
    for fn in ("config.json", "tokenizer.json", "tokenizer_config.json",
               "chat_template.jinja", "preprocessor_config.json", "README.md"):
        src = os.path.join(args.base, fn)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(args.out, fn))
    # audio_tokenizer subdir
    at_src = os.path.join(args.base, "audio_tokenizer")
    if os.path.isdir(at_src):
        dst = os.path.join(args.out, "audio_tokenizer")
        if os.path.exists(dst):
            shutil.rmtree(dst)
        shutil.copytree(at_src, dst)

    print("DONE.", flush=True)


if __name__ == "__main__":
    main()
