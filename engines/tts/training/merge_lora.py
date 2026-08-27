#!/usr/bin/env python3
"""Merge a trained OmniVoice LoRA adapter into the base model for deployment.

Usage:
    python merge_lora.py --base /opt/starlight-venvs/models/OmniVoice \
        --adapter exp/qiqi_mi_lora/checkpoint-1500 \
        --out /opt/starlight-venvs/models/OmniVoice-qiqi-mi-lora

Produces a full merged checkpoint dir loadable by OmniVoice.from_pretrained().
"""
import argparse
import os

import torch


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--adapter", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    from omnivoice import OmniVoice
    from peft import PeftModel

    print(f"Loading base from {args.base} ...", flush=True)
    model = OmniVoice.from_pretrained(args.base, dtype=torch.float16)

    print(f"Attaching adapter from {args.adapter} ...", flush=True)
    model = PeftModel.from_pretrained(model, args.adapter)

    print("Merging ...", flush=True)
    model = model.merge_and_unload()

    print(f"Saving merged model to {args.out} ...", flush=True)
    os.makedirs(args.out, exist_ok=True)
    model.save_pretrained(args.out)

    # copy non-weight files the loader needs
    import shutil
    for fn in ("config.json", "tokenizer.json", "tokenizer_config.json",
               "chat_template.jinja", "preprocessor_config.json"):
        src = os.path.join(args.base, fn)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(args.out, fn))
    # audio_tokenizer subdir
    at_src = os.path.join(args.base, "audio_tokenizer")
    if os.path.isdir(at_src):
        shutil.copytree(at_src, os.path.join(args.out, "audio_tokenizer"),
                        dirs_exist_ok=True)

    print("Done.", flush=True)


if __name__ == "__main__":
    main()
