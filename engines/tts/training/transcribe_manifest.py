#!/usr/bin/env python3
"""Transcribe all Moonlight output WAVs -> JSONL training manifest for OmniVoice LoRA.

Each output WAV is a synthesized qiqi/mi utterance. We transcribe with
faster-whisper to recover the text, then emit JSONL lines:
    {"id":..., "audio_path":..., "text":..., "language_id":"en"}
"""
import glob, json, os, sys, time

OUT_DIR = "/home/starlight/.hermes/moonlight-tts/output"
MANIFEST = "/home/starlight/Projects/starlight/engines/tts/training/data/qiqi_mi_train.jsonl"

os.makedirs(os.path.dirname(MANIFEST), exist_ok=True)
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

from faster_whisper import WhisperModel

# local cached snapshot (avoids any network)
MODEL_PATH = glob.glob(
    "/home/starlight/.cache/huggingface/hub/"
    "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo/snapshots/*"
)[0]

print(f"Loading faster-whisper from {MODEL_PATH} (int8, cuda)...", flush=True)
model = WhisperModel(MODEL_PATH, device="cuda", compute_type="int8")

wavs = sorted(glob.glob(os.path.join(OUT_DIR, "*.wav")))
print(f"Found {len(wavs)} wavs", flush=True)

rows = []
t0 = time.time()
for i, w in enumerate(wavs):
    try:
        segs, info = model.transcribe(w, language="en", beam_size=1,
                                      vad_filter=True)
        text = " ".join(s.text.strip() for s in segs).strip()
    except Exception as e:
        print(f"  [skip] {os.path.basename(w)}: {e}", flush=True)
        continue
    if not text:
        continue
    rows.append({
        "id": os.path.splitext(os.path.basename(w))[0],
        "audio_path": w,
        "text": text,
        "language_id": "en",
    })
    if (i + 1) % 20 == 0:
        print(f"  {i+1}/{len(wavs)} done ({time.time()-t0:.0f}s)", flush=True)

with open(MANIFEST, "w") as f:
    for r in rows:
        f.write(json.dumps(r, ensure_ascii=False) + "\n")

print(f"\nWrote {len(rows)} rows -> {MANIFEST}")
print(f"Total time: {time.time()-t0:.0f}s")
