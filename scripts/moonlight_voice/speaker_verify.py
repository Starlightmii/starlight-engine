#!/usr/bin/env python3
"""Speaker verification — SpeechBrain ECAPA-TDNN (spec §7).

Enrolls the user's voice and verifies identity via cosine similarity against
an allowlist of 192-dim embeddings. CPU-only (the 6GB GPU is at budget).

Commands:
  enroll [--name starlight] [--clips N]   Record N mic clips (3s each) -> embedding
  enroll-file <wav> [--name starlight]    Enroll from an existing WAV (testing)
  verify <wav> [--name starlight]         Score a WAV against the allowlist
  verify-mic [--name starlight]           Record 3s from mic and verify
  list                                   Show enrolled speakers + scores
  threshold [N]                           Show or set decision threshold (default 0.55)

Policy (spec §7): verification runs ONLY when identity matters (sensitive
commands) — never for small talk, never as speech detection.

Run (CPU only):
  /run/media/starlight/Data\\ Storage/MOONLIGHT\\ V2/.venv/bin/python3 -u ~/.hermes/scripts/speaker_verify.py ...
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import warnings
import numpy as np

warnings.filterwarnings('ignore')

SPEAKER_DIR = os.path.expanduser('~/.hermes/speaker')
EMBED_DIR = os.path.join(SPEAKER_DIR, 'embeddings')
THRESHOLD_FILE = os.path.join(SPEAKER_DIR, 'threshold.json')
DEFAULT_THRESHOLD = 0.55
SAMPLE_RATE = 16000
CLIP_SECONDS = 3
MODEL_SOURCE = 'speechbrain/spkrec-ecapa-voxceleb'


def _classifier():
    from speechbrain.inference.speaker import EncoderClassifier
    return EncoderClassifier.from_hparams(source=MODEL_SOURCE, run_opts={'device': 'cpu'})


def _record_mic(seconds=CLIP_SECONDS, out_path=None):
    """Record from the default PulseAudio source via ffmpeg. Returns WAV path."""
    tmp = out_path or tempfile.mktemp(suffix='.wav', dir=os.path.join(SPEAKER_DIR, 'tmp'))
    os.makedirs(os.path.dirname(tmp), exist_ok=True)
    subprocess.run([
        '/usr/bin/ffmpeg', '-hide_banner', '-loglevel', 'error',
        '-fflags', '+genpts', '-async', '1',
        '-f', 'pulse', '-i', 'default',
        '-ac', '1', '-ar', str(SAMPLE_RATE),
        '-af', 'highpass=f=300,afftdn=nr=15,volume=10',
        '-t', str(seconds), '-y', tmp,
    ], check=True)
    return tmp


def _load_audio(wav_path):
    """Load mono 16k float32 from a WAV."""
    import wave
    w = wave.open(wav_path, 'rb')
    if w.getframerate() != SAMPLE_RATE:
        # resample via ffmpeg to 16k mono
        tmp = tempfile.mktemp(suffix='.wav', dir=os.path.join(SPEAKER_DIR, 'tmp'))
        subprocess.run(['/usr/bin/ffmpeg', '-y', '-loglevel', 'error', '-i', wav_path,
                        '-ac', '1', '-ar', str(SAMPLE_RATE), tmp], check=True)
        wav_path = tmp
        w = wave.open(wav_path, 'rb')
    data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    w.close()
    return data.astype(np.float32) / 32768.0


def _embedding(classifier, audio_f32):
    import torch
    with torch.no_grad():
        emb = classifier.encode_batch(torch.from_numpy(audio_f32).unsqueeze(0))
    return emb.squeeze().cpu().numpy().astype(np.float32)


def _cosine(a, b):
    a = a / (np.linalg.norm(a) + 1e-9)
    b = b / (np.linalg.norm(b) + 1e-9)
    return float(np.dot(a, b))


def _threshold():
    try:
        with open(THRESHOLD_FILE) as f:
            return float(json.load(f).get('threshold', DEFAULT_THRESHOLD))
    except Exception:
        return DEFAULT_THRESHOLD


def _set_threshold(t):
    os.makedirs(SPEAKER_DIR, exist_ok=True)
    with open(THRESHOLD_FILE, 'w') as f:
        json.dump({'threshold': float(t)}, f)
    return float(t)


def _emb_path(name):
    return os.path.join(EMBED_DIR, f'{name}.npy')


def cmd_enroll(args):
    classifier = _classifier()
    os.makedirs(EMBED_DIR, exist_ok=True)
    embs = []
    for i in range(args.clips):
        print(f"  recording clip {i+1}/{args.clips} ({CLIP_SECONDS}s) — speak naturally...", flush=True)
        wav = _record_mic()
        audio = _load_audio(wav)
        embs.append(_embedding(classifier, audio))
        os.unlink(wav)
    emb = np.mean(embs, axis=0)
    emb = emb / (np.linalg.norm(emb) + 1e-9)
    np.save(_emb_path(args.name), emb)
    print(f"✅ enrolled '{args.name}' ({args.clips} clips, 192-dim mean embedding) -> {_emb_path(args.name)}")


def cmd_enroll_file(args):
    classifier = _classifier()
    os.makedirs(EMBED_DIR, exist_ok=True)
    audio = _load_audio(args.wav)
    emb = _embedding(classifier, audio)
    emb = emb / (np.linalg.norm(emb) + 1e-9)
    np.save(_emb_path(args.name), emb)
    print(f"✅ enrolled '{args.name}' from {args.wav} -> {_emb_path(args.name)}")


def _scores(audio_f32):
    classifier = _classifier()
    emb = _embedding(classifier, audio_f32)
    scores = {}
    for f in sorted(os.listdir(EMBED_DIR)) if os.path.isdir(EMBED_DIR) else []:
        if f.endswith('.npy'):
            name = f[:-4]
            enrolled = np.load(os.path.join(EMBED_DIR, f))
            scores[name] = _cosine(emb, enrolled)
    return scores


def cmd_verify(args):
    audio = _load_audio(args.wav)
    scores = _scores(audio)
    th = _threshold()
    if not scores:
        print("no enrolled speakers — run enroll first")
        return 2
    if args.name:
        score = scores.get(args.name)
        if score is None:
            print(f"no enrollment for '{args.name}'")
            return 2
        verdict = "MATCH" if score >= th else "REJECT"
        print(f"{verdict}: {args.name} cosine={score:.3f} (threshold {th})")
        return 0 if score >= th else 1
    for name, score in sorted(scores.items(), key=lambda x: -x[1]):
        verdict = "MATCH" if score >= th else "reject"
        print(f"  {name}: cosine={score:.3f} -> {verdict}")
    return 0 if max(scores.values()) >= th else 1


def cmd_verify_mic(args):
    print(f"  recording {CLIP_SECONDS}s from mic — speak naturally...", flush=True)
    wav = _record_mic()
    try:
        audio = _load_audio(wav)
    finally:
        os.unlink(wav)
    return cmd_verify(argparse.Namespace(wav=wav, name=args.name))


def cmd_list(args):
    th = _threshold()
    if not os.path.isdir(EMBED_DIR) or not os.listdir(EMBED_DIR):
        print("no enrolled speakers")
        return
    for f in sorted(os.listdir(EMBED_DIR)):
        if f.endswith('.npy'):
            print(f"  {f[:-4]} (embedding {os.path.getsize(os.path.join(EMBED_DIR, f))} bytes)")
    print(f"threshold: {th}")


def cmd_threshold(args):
    if args.value is not None:
        print(f"threshold set to {_set_threshold(args.value)}")
    else:
        print(f"threshold: {_threshold()}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='cmd', required=True)
    e = sub.add_parser('enroll'); e.add_argument('--name', default='starlight'); e.add_argument('--clips', type=int, default=3); e.set_defaults(fn=cmd_enroll)
    ef = sub.add_parser('enroll-file'); ef.add_argument('wav'); ef.add_argument('--name', default='starlight'); ef.set_defaults(fn=cmd_enroll_file)
    v = sub.add_parser('verify'); v.add_argument('wav'); v.add_argument('--name', default=None); v.set_defaults(fn=cmd_verify)
    vm = sub.add_parser('verify-mic'); vm.add_argument('--name', default=None); vm.set_defaults(fn=cmd_verify_mic)
    l = sub.add_parser('list'); l.set_defaults(fn=cmd_list)
    t = sub.add_parser('threshold'); t.add_argument('value', type=float, nargs='?', default=None); t.set_defaults(fn=cmd_threshold)
    args = ap.parse_args()
    sys.exit(args.fn(args) or 0)


if __name__ == '__main__':
    main()
