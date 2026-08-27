#!/usr/bin/env python3
"""Generate an A/B test sample from the merged Qiqi+Mi LoRA model."""
import os
import time
import numpy as np
import soundfile as sf
import torch

MODEL = "/opt/starlight-venvs/models/OmniVoice-qiqi-mi-lora"
REF_AUDIO = "/home/starlight/.hermes/moonlight-tts/qiqi_tts/ref_audio/ref.wav"
REF_TEXT = "Hi, I'm Qiqi, your AI companion."
OUT = "/tmp/omnivoice_out/omnivoice_merged_qiqi_ab.wav"

TEXT = ("Starlight, the LoRA training is complete and the adapter is merged "
        "into the base model. This is my voice running on the new OmniVoice engine.")

def main():
    from omnivoice import OmniVoice, VoiceClonePrompt
    os.makedirs(os.path.dirname(OUT), exist_ok=True)

    print("Loading merged model...", flush=True)
    t0 = time.time()
    model = OmniVoice.from_pretrained(MODEL, dtype=torch.float16)
    print(f"  loaded in {time.time()-t0:.1f}s", flush=True)

    # Build a Qiqi clone prompt from the reference audio
    print("Creating Qiqi clone prompt...", flush=True)
    prompt = model.create_voice_clone_prompt(ref_audio=REF_AUDIO, ref_text=REF_TEXT)

    print("Generating...", flush=True)
    t0 = time.time()
    audio = model.generate(
        text=TEXT,
        voice_clone_prompt=prompt,
        num_step=10,
    )
    torch.cuda.synchronize()
    gen_ms = (time.time() - t0) * 1000

    wav = np.asarray(audio[0], dtype=np.float32)
    dur = len(wav) / 24000
    sf.write(OUT, wav, 24000)
    print(f"  gen {gen_ms:.0f} ms, audio {dur:.2f}s, RTF {gen_ms/1000/dur:.2f}x", flush=True)
    print(f"WROTE {OUT}", flush=True)

if __name__ == "__main__":
    main()
