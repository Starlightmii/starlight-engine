#!/usr/bin/env python3
"""extract_ref_cache.py — Extracts (prompt_semantic, refer_spec, sv_emb) once from ref.wav,
writing a compact SREF ref_cache.bin so the C++ ggml runtime never loads CNHubert, VQ, or ERes2Net.

Supports two extraction backends:
  1. PyTorch / GSV-TTS-Lite direct mode (recommended, matches prep_voice_assets.sh):
       python3 tools/extract_ref_cache.py --sovits-pth voice.pth --ref-wav ref.wav --out voice_ref.bin [--models-dir ~/.cache/gsv]
  2. ONNX Runtime mode (uses exported ssl.onnx, vq_encoder.onnx, [sv_embedding.onnx]):
       python3 tools/extract_ref_cache.py --onnx-dir /path/to/onnx --ref-wav ref.wav --out voice_ref.bin
"""
import argparse
import os
import struct
import types
import wave
from pathlib import Path
import numpy as np


def load_wav_mono(path: str, target_sr: int) -> np.ndarray:
    with wave.open(path, "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    assert sw == 2, f"Expected 16-bit PCM WAV, got {sw*8}-bit"
    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if nch > 1:
        pcm = pcm.reshape(-1, nch).mean(axis=1)
    if sr != target_sr:
        n_out = int(round(len(pcm) * target_sr / sr))
        x_old = np.linspace(0, 1, len(pcm), endpoint=False)
        x_new = np.linspace(0, 1, n_out, endpoint=False)
        pcm = np.interp(x_new, x_old, pcm).astype(np.float32)
    return pcm


def compute_stft_mag(y: np.ndarray, n_fft: int = 2048, hop: int = 640, win: int = 2048) -> np.ndarray:
    pad = (n_fft - hop) // 2
    y_pad = np.pad(y, (pad, pad), mode="reflect")
    window = np.hanning(win + 1)[:-1].astype(np.float32)
    n_frames = 1 + (len(y_pad) - n_fft) // hop
    frames = np.lib.stride_tricks.as_strided(
        y_pad, shape=(n_frames, n_fft), strides=(y_pad.strides[0] * hop, y_pad.strides[0])
    )
    spec = np.fft.rfft(frames * window[None, :], axis=1)
    mag = np.sqrt(spec.real ** 2 + spec.imag ** 2 + 1e-6).astype(np.float32)
    return mag.T  # (n_fft//2 + 1, n_frames)


def save_ref_cache(out_path: str, prompt_semantic: np.ndarray, refer_spec: np.ndarray, sv_emb: np.ndarray):
    ps = np.ascontiguousarray(prompt_semantic, dtype=np.int32).ravel()
    rs = np.ascontiguousarray(refer_spec, dtype=np.float32)
    sv = np.ascontiguousarray(sv_emb, dtype=np.float32).ravel()
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(b"SREF")
        f.write(struct.pack("<II", 1, len(ps)))
        f.write(ps.tobytes())
        f.write(struct.pack("<II", rs.shape[0], rs.shape[1]))
        f.write(rs.tobytes())
        f.write(struct.pack("<I", len(sv)))
        f.write(sv.tobytes())
    print(f"Wrote {out_path}: {os.path.getsize(out_path)/1024:.1f} KB (prompt={len(ps)}, spec={rs.shape}, sv={len(sv)})")


def extract_with_onnx(onnx_dir: str, ref_wav: str):
    import onnxruntime as ort

    wav16 = load_wav_mono(ref_wav, 16000)
    wav32 = load_wav_mono(ref_wav, 32000)

    ssl_sess = ort.InferenceSession(os.path.join(onnx_dir, "ssl.onnx"), providers=["CPUExecutionProvider"])
    ssl_in = ssl_sess.get_inputs()[0].name
    ssl_out = ssl_sess.run(None, {ssl_in: wav16[None, :].astype(np.float32)})[0]

    vq_sess = ort.InferenceSession(os.path.join(onnx_dir, "vq_encoder.onnx"), providers=["CPUExecutionProvider"])
    vq_in = vq_sess.get_inputs()[0].name
    codes = vq_sess.run(None, {vq_in: ssl_out})[0]

    refer_spec = compute_stft_mag(wav32)

    sv_path = os.path.join(onnx_dir, "sv_embedding.onnx")
    if os.path.exists(sv_path):
        sv_sess = ort.InferenceSession(sv_path, providers=["CPUExecutionProvider"])
        sv_in = sv_sess.get_inputs()[0].name
        sv_emb = sv_sess.run(None, {sv_in: wav16[None, :].astype(np.float32)})[0]
    else:
        sv_emb = np.zeros((20480,), dtype=np.float32)

    return codes, refer_spec, sv_emb


def extract_with_pth(sovits_pth: str, ref_wav: str, models_dir: str):
    import torch
    import torchaudio
    from gsv_tts.GPT_SoVITS.Featurizer import CNHubert
    from gsv_tts.GPT_SoVITS.SV import ERes2Net
    from gsv_tts.GPT_SoVITS.SoVITS.models import SynthesizerTrn

    mdir = Path(models_dir).expanduser()
    cnhubert_path = mdir / "chinese-hubert-base"
    sv_path = mdir / "sv" / "pretrained_eres2netv2w24s4ep4.ckpt"
    assert cnhubert_path.exists(), f"Missing CNHubert dir: {cnhubert_path} (pass --models-dir)"
    assert sv_path.exists(), f"Missing ERes2Net ckpt: {sv_path} (pass --models-dir)"

    ckpt = torch.load(sovits_pth, map_location="cpu", weights_only=False)
    hps = ckpt["config"]
    sr_target = int(hps["data"]["sampling_rate"])
    n_fft = int(hps["data"]["filter_length"])
    hop = int(hps["data"]["hop_length"])
    win = int(hps["data"]["win_length"])

    mcfg = dict(hps["model"])
    mcfg["spec_channels"] = n_fft // 2 + 1
    mcfg["segment_size"] = hps["train"]["segment_size"] // hop
    mcfg["n_speakers"] = hps["data"]["n_speakers"]
    mcfg["version"] = "v2ProPlus"

    net = SynthesizerTrn(**mcfg)
    net.load_state_dict(ckpt["weight"], strict=False)
    net.eval().float()

    cfg = types.SimpleNamespace(device=torch.device("cpu"), dtype=torch.float32)
    cnhubert = CNHubert(cnhubert_path, cfg)
    sv_model = ERes2Net(sv_path, cfg)

    wav, sr0 = torchaudio.load(ref_wav)
    wav = wav.float()
    if wav.shape[0] > 1:
        wav = wav.mean(dim=0, keepdim=True)

    wav_target = torchaudio.functional.resample(wav, sr0, sr_target) if sr0 != sr_target else wav
    maxx = wav_target.abs().max()
    if maxx > 1.0:
        wav_target = wav_target / min(2.0, float(maxx))

    wav16 = torchaudio.functional.resample(wav_target, sr_target, 16000)

    with torch.inference_mode():
        # Match GSV-TTS-Lite TTS._get_prompt: append 0.3s trailing silence before CNHubert
        silence = torch.zeros((1, int(16000 * 0.3)), dtype=torch.float32)
        wav16_pad = torch.cat([wav16, silence], dim=1)
        ssl_content = cnhubert.model(wav16_pad)["last_hidden_state"].transpose(1, 2)
        codes = net.extract_latent(ssl_content)[0, 0].cpu().numpy().astype(np.int32)

        spec_tf = torchaudio.transforms.Spectrogram(
            n_fft=n_fft,
            win_length=win,
            hop_length=hop,
            center=True,
            pad_mode="reflect",
            power=1.0,
        )
        refer_spec = spec_tf(wav_target)[0].cpu().numpy().astype(np.float32)
        sv_emb = sv_model.compute_embedding3(wav16).cpu().numpy().astype(np.float32)

    return codes, refer_spec, sv_emb


def main():
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--sovits-pth", help="SoVITS v2ProPlus .pth checkpoint (PyTorch / GSV-TTS-Lite mode)")
    src.add_argument("--onnx-dir", help="Dir containing ssl.onnx, vq_encoder.onnx, [sv_embedding.onnx]")
    ap.add_argument(
        "--models-dir",
        default=os.environ.get("GSV_MODELS_DIR", os.path.expanduser("~/.cache/gsv")),
        help="GSV-TTS-Lite models dir containing chinese-hubert-base/ and sv/ (default: $GSV_MODELS_DIR or ~/.cache/gsv)",
    )
    ap.add_argument("--ref-wav", required=True, help="Path to reference .wav")
    ap.add_argument("--out", required=True, help="Output SREF ref_cache.bin")
    args = ap.parse_args()

    if args.sovits_pth:
        codes, refer_spec, sv_emb = extract_with_pth(args.sovits_pth, args.ref_wav, args.models_dir)
    else:
        codes, refer_spec, sv_emb = extract_with_onnx(args.onnx_dir, args.ref_wav)

    save_ref_cache(args.out, codes, refer_spec, sv_emb)


if __name__ == "__main__":
    main()
