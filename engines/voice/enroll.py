"""Create speaker embedding from voice sample."""
import os, sys, torch, numpy as np
from scipy.io import wavfile

os.environ["PYTHONPATH"] = ""

sample_path = sys.argv[1]
output_path = sys.argv[2]

print(f"Loading audio: {sample_path}")
sr, audio = wavfile.read(sample_path)
if audio.dtype != np.float32:
    audio = audio.astype(np.float32) / 32768.0
print(f"  sr={sr} dur={len(audio)/sr:.1f}s")

print("Loading SpeechBrain ECAPA-TDNN...")
from speechbrain.inference.speaker import EncoderClassifier
classifier = EncoderClassifier.from_hparams(
    source="speechbrain/spkrec-ecapa-voxceleb",
    run_opts={"device": "cpu"},
)

print("Encoding embedding...")
tensor = torch.from_numpy(audio).unsqueeze(0)
embedding = classifier.encode_batch(tensor).squeeze()
print(f"  embedding shape: {embedding.shape}")

os.makedirs(os.path.dirname(output_path), exist_ok=True)
torch.save(embedding, output_path)
print(f"Saved: {output_path}")
print(f"  norm: {torch.norm(embedding).item():.4f}")
print("✅ Done — speaker embedding created")
