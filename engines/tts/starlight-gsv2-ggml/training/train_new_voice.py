#!/usr/bin/env python3
"""
train_new_voice.py — End-to-end voice training & native GGUF packer for starlight-gsv2-ggml (v8.6+).

Stages (idempotent; rerun any stage with --force):
  1. prep  : ffmpeg 32 kHz mono PCM16, 40 Hz HPF + DC removal + -20 LUFS normalization + 3-12s silence slicing
  2. asr   : faster-whisper transcription -> GPT-SoVITS .list (preserves sidecar .txt/.lab or existing .list)
  3. ref   : auto-picks cleanest 4-8s reference clip (or uses --ref-wav / --ref-text) for SREF + SGE1
  4. train : GPT-SoVITS v2ProPlus (1a/1b/1c + S2 s2Gv2ProPlus.pth + S1 s1v3.ckpt) with 6 GB VRAM OOM guard,
             OR --mode colab to emit a self-contained Colab T4/L4 training script + dataset tarball
  5. pack  : invokes scripts/prep_voice_assets.sh -> <voice>_t2s_q8_0.gguf, <voice>_sovits_mixed.gguf,
             <voice>_ref.bin, <voice>_ge.bin + SHA256SUMS.txt + ready-to-use starlight_tts_ggml --voice flag.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import wave
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
ENGINE_ROOT = SCRIPT_DIR.parent
DATA_ROOT = ENGINE_ROOT.parent
DEFAULT_PACK_PY = "/opt/starlight-venvs/gsv-tts-lite-env/bin/python"
DEFAULT_GSV_CACHE = Path.home() / ".cache" / "gsv"
DEFAULT_PRETRAINED = DATA_ROOT / "pretrained_models"
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".opus", ".aac"}
LANG_MAP = {"en": "EN", "zh": "ZH", "ja": "JA", "ko": "KO"}


def run_cmd(cmd: List[str], cwd: Optional[Path] = None, env: Optional[Dict[str, str]] = None,
            check: bool = True, dry_run: bool = False) -> subprocess.CompletedProcess:
    pretty = " ".join(f'"{c}"' if " " in str(c) else str(c) for c in cmd)
    print(f"$ {pretty}", flush=True)
    if dry_run:
        return subprocess.CompletedProcess(cmd, 0, "", "")
    r = subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, capture_output=True, text=True)
    if r.stdout.strip():
        print(r.stdout[-1500:], flush=True)
    if r.returncode != 0:
        if r.stderr.strip():
            print(r.stderr[-2000:], file=sys.stderr, flush=True)
        if check:
            raise RuntimeError(f"Command failed (rc={r.returncode}): {pretty}")
    return r


def stage_marker(work_dir: Path, name: str) -> Path:
    return work_dir / ".stages" / f"{name}.done"


def is_stage_done(work_dir: Path, name: str, force: bool) -> bool:
    return (not force) and stage_marker(work_dir, name).exists()


def mark_stage_done(work_dir: Path, name: str) -> None:
    m = stage_marker(work_dir, name)
    m.parent.mkdir(parents=True, exist_ok=True)
    m.write_text("ok\n", encoding="utf-8")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def wav_metrics(wav_path: Path) -> Tuple[float, float, int]:
    """Return (duration_sec, rms_dbfs, clip_count) for 16-bit PCM mono/stereo WAV."""
    with wave.open(str(wav_path), "rb") as w:
        sr = w.getframerate()
        nch = w.getnchannels()
        sw = w.getsampwidth()
        nf = w.getnframes()
        raw = w.readframes(nf)
    dur = nf / float(sr) if sr else 0.0
    if sw != 2 or not raw:
        return dur, -99.0, 0
    count = len(raw) // 2
    samples = struct.unpack(f"<{count}h", raw)
    sq_sum = 0.0
    clips = 0
    for s in samples:
        if abs(s) >= 32760:
            clips += 1
        sq_sum += (s / 32768.0) ** 2
    rms = math.sqrt(sq_sum / max(1, count))
    db = 20.0 * math.log10(max(rms, 1e-9))
    return dur, db, clips


def stage_prep(args: argparse.Namespace, work_dir: Path) -> Path:
    wav_out = work_dir / "wav32k"
    if is_stage_done(work_dir, "prep", args.force):
        print(f"[prep] Skipping (already done: {wav_out})", flush=True)
        return wav_out

    if not args.audio_dir:
        raise ValueError("--audio-dir is required for stage 'prep'")
    src_dir = Path(args.audio_dir).resolve()
    if not src_dir.is_dir():
        raise FileNotFoundError(f"Audio directory not found: {src_dir}")

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found in PATH")

    raw_files = sorted(p for p in src_dir.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXTS)
    if not raw_files:
        raise RuntimeError(f"No audio files ({', '.join(sorted(AUDIO_EXTS))}) found in {src_dir}")

    print(f"[prep] Found {len(raw_files)} input audio file(s) in {src_dir}", flush=True)
    if args.dry_run:
        print(f"[prep] DRY-RUN: would normalize (32 kHz mono PCM16, 40 Hz HPF, -20 LUFS) and slice 3-12s clips into {wav_out}")
        return wav_out

    wav_out.mkdir(parents=True, exist_ok=True)
    tmp_norm = work_dir / "tmp_norm"
    tmp_norm.mkdir(parents=True, exist_ok=True)

    clip_idx = 0
    for src in raw_files:
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", src.stem).strip("_") or f"clip_{clip_idx:04d}"
        norm_wav = tmp_norm / f"{stem}.wav"
        # High-pass 40 Hz + DC removal + -20 LUFS loudnorm -> 32 kHz mono PCM16
        af = "highpass=f=40,dcshift=0,loudnorm=I=-20:TP=-1.5:LRA=11"
        run_cmd([
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src), "-ac", "1", "-ar", "32000", "-af", af,
            "-c:a", "pcm_s16le", str(norm_wav),
        ])
        dur, _, _ = wav_metrics(norm_wav)
        if dur <= 12.5:
            if dur >= 1.5:
                clip_idx += 1
                dst = wav_out / f"{args.voice}_{clip_idx:04d}_{stem}.wav"
                shutil.copy2(norm_wav, dst)
                # Carry sidecar .txt/.lab if present
                for ext in (".txt", ".lab"):
                    sc = src.with_suffix(ext)
                    if sc.is_file():
                        shutil.copy2(sc, dst.with_suffix(".txt"))
                        break
        else:
            # Slice long audio into <=10s segments via ffmpeg segment muxer after silence-trim
            seg_pat = tmp_norm / f"{stem}_seg_%04d.wav"
            run_cmd([
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(norm_wav),
                "-af", "silenceremove=start_periods=1:start_threshold=-45dB:stop_periods=-1:stop_duration=0.4:stop_threshold=-45dB",
                "-f", "segment", "-segment_time", "9.5",
                "-ac", "1", "-ar", "32000", "-c:a", "pcm_s16le", str(seg_pat),
            ])
            for seg in sorted(tmp_norm.glob(f"{stem}_seg_*.wav")):
                sdur, sdb, _ = wav_metrics(seg)
                if 2.0 <= sdur <= 13.0 and sdb > -45.0:
                    clip_idx += 1
                    shutil.copy2(seg, wav_out / f"{args.voice}_{clip_idx:04d}_{seg.stem}.wav")

    shutil.rmtree(tmp_norm, ignore_errors=True)
    if clip_idx == 0:
        raise RuntimeError("No usable 2-12s clips remained after normalization/slicing.")
    print(f"[prep] Wrote {clip_idx} clean 32 kHz mono WAV clip(s) to {wav_out}", flush=True)
    mark_stage_done(work_dir, "prep")
    return wav_out


def stage_asr(args: argparse.Namespace, work_dir: Path, wav_dir: Path) -> Path:
    list_path = work_dir / f"{args.voice}.list"
    if is_stage_done(work_dir, "asr", args.force) and list_path.exists():
        print(f"[asr] Skipping (already done: {list_path})", flush=True)
        return list_path

    lang_code = LANG_MAP[args.lang.lower()]
    if args.dry_run:
        print(f"[asr] DRY-RUN: would transcribe WAVs in {wav_dir} ({lang_code}) -> {list_path} (preserving sidecar .txt)")
        return list_path

    wavs = sorted(wav_dir.glob("*.wav"))
    if not wavs:
        raise RuntimeError(f"No WAV files found in {wav_dir}. Run --stage prep first.")

    # Check if an existing .list was supplied in --audio-dir
    existing_map: Dict[str, str] = {}
    if args.audio_dir:
        for lf in Path(args.audio_dir).glob("*.list"):
            for line in lf.read_text(encoding="utf-8", errors="ignore").splitlines():
                parts = line.split("|")
                if len(parts) >= 4:
                    existing_map[Path(parts[0]).stem] = parts[3].strip()

    need_asr: List[Path] = []
    transcripts: Dict[Path, str] = {}
    for w in wavs:
        sc = w.with_suffix(".txt")
        if sc.is_file() and sc.read_text(encoding="utf-8", errors="ignore").strip():
            transcripts[w] = sc.read_text(encoding="utf-8", errors="ignore").strip()
        elif w.stem in existing_map:
            transcripts[w] = existing_map[w.stem]
        else:
            need_asr.append(w)

    if need_asr:
        print(f"[asr] Transcribing {len(need_asr)} clip(s) with faster-whisper ({args.whisper_model})...", flush=True)
        asr_script = f"""
import json, sys
from pathlib import Path
from faster_whisper import WhisperModel
model = WhisperModel({args.whisper_model!r}, device="auto", compute_type="int8")
out = {{}}
for p in json.loads(sys.argv[1]):
    segs, _ = model.transcribe(p, language={args.lang.lower()!r}, vad_filter=True, beam_size=5)
    txt = " ".join(s.text.strip() for s in segs).strip().replace("|", " ")
    out[p] = txt
print(json.dumps(out))
"""
        py = args.train_python or sys.executable
        r = run_cmd([py, "-c", asr_script, json.dumps([str(p) for p in need_asr])], check=False)
        if r.returncode != 0:
            raise RuntimeError(
                "faster-whisper transcription failed. Install faster-whisper in your training venv "
                "(pip install faster-whisper) or provide sidecar .txt files next to your WAVs."
            )
        parsed = json.loads(r.stdout.strip().splitlines()[-1])
        for p_str, txt in parsed.items():
            if txt:
                transcripts[Path(p_str)] = txt

    lines = []
    for w in wavs:
        txt = transcripts.get(w, "").replace("|", " ").strip()
        if txt:
            lines.append(f"{w.resolve()}|{args.voice}|{lang_code}|{txt}")
    if not lines:
        raise RuntimeError("No transcripts produced; cannot build GPT-SoVITS .list.")

    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[asr] Wrote {len(lines)} labeled entries to {list_path}", flush=True)
    mark_stage_done(work_dir, "asr")
    return list_path


def stage_ref(args: argparse.Namespace, work_dir: Path, wav_dir: Path, list_path: Path) -> Tuple[Path, str]:
    ref_meta = work_dir / "ref_choice.json"
    if args.ref_wav:
        ref_wav = Path(args.ref_wav).resolve()
        ref_text = args.ref_text or ""
        if not args.dry_run:
            ref_meta.write_text(json.dumps({"ref_wav": str(ref_wav), "ref_text": ref_text}, indent=2))
        print(f"[ref] Using explicit reference clip: {ref_wav}", flush=True)
        return ref_wav, ref_text

    if is_stage_done(work_dir, "ref", args.force) and ref_meta.exists():
        meta = json.loads(ref_meta.read_text(encoding="utf-8"))
        print(f"[ref] Reusing selected reference clip: {meta['ref_wav']}", flush=True)
        return Path(meta["ref_wav"]), meta.get("ref_text", "")

    if args.dry_run:
        print(f"[ref] DRY-RUN: would auto-select cleanest 4-8s clip from {wav_dir} for SREF + SGE1")
        return wav_dir / f"{args.voice}_ref.wav", ""

    text_by_wav: Dict[str, str] = {}
    if list_path.exists():
        for line in list_path.read_text(encoding="utf-8").splitlines():
            parts = line.split("|")
            if len(parts) >= 4:
                text_by_wav[str(Path(parts[0]).resolve())] = parts[3].strip()

    best_score = -1e9
    best_wav: Optional[Path] = None
    best_info = ""
    for w in sorted(wav_dir.glob("*.wav")):
        dur, db, clips = wav_metrics(w)
        if dur < 2.5 or dur > 10.5:
            continue
        # Prefer ~5.8s duration, ~-20 dBFS loudness, 0 clips, non-empty transcript
        dur_pen = abs(dur - 5.8) * 1.5
        db_pen = abs(db - (-20.0)) * 0.4
        clip_pen = clips * 5.0
        txt_bonus = 2.0 if text_by_wav.get(str(w.resolve())) else 0.0
        score = 10.0 + txt_bonus - dur_pen - db_pen - clip_pen
        if score > best_score:
            best_score = score
            best_wav = w
            best_info = f"dur={dur:.2f}s rms={db:.1f}dB clips={clips}"

    if best_wav is None:
        all_wavs = sorted(wav_dir.glob("*.wav"))
        if not all_wavs:
            raise RuntimeError(f"No WAVs in {wav_dir} to pick reference from.")
        best_wav = all_wavs[0]
        best_info = "fallback first clip"

    ref_text = text_by_wav.get(str(best_wav.resolve()), "")
    ref_meta.write_text(json.dumps({
        "ref_wav": str(best_wav.resolve()),
        "ref_text": ref_text,
        "metrics": best_info,
    }, indent=2), encoding="utf-8")
    print(f"[ref] Auto-selected reference clip: {best_wav.name} ({best_info})", flush=True)
    mark_stage_done(work_dir, "ref")
    return best_wav.resolve(), ref_text


def _link_pretrained_models(gsv_repo: Path) -> None:
    pm = gsv_repo / "GPT_SoVITS" / "pretrained_models"
    (pm / "v2Pro").mkdir(parents=True, exist_ok=True)
    links = [
        (DEFAULT_GSV_CACHE / "s1v3.ckpt", pm / "s1v3.ckpt"),
        (DEFAULT_GSV_CACHE / "s2Gv2ProPlus.pth", pm / "v2Pro" / "s2Gv2ProPlus.pth"),
        (DEFAULT_GSV_CACHE / "s2Dv2ProPlus.pth", pm / "v2Pro" / "s2Dv2ProPlus.pth"),
        (DEFAULT_GSV_CACHE / "chinese-hubert-base", pm / "chinese-hubert-base"),
        (DEFAULT_GSV_CACHE / "sv", pm / "sv"),
        (DEFAULT_PRETRAINED / "chinese-roberta-wwm-ext-large", pm / "chinese-roberta-wwm-ext-large"),
    ]
    for src, dst in links:
        if src.exists() and not dst.exists():
            dst.symlink_to(src)


def _emit_colab_bundle(args: argparse.Namespace, work_dir: Path, wav_dir: Path, list_path: Path) -> Path:
    colab_dir = work_dir / "colab_bundle"
    colab_dir.mkdir(parents=True, exist_ok=True)
    tar_path = colab_dir / f"{args.voice}_dataset.tar.gz"
    script_path = colab_dir / f"colab_train_{args.voice}.py"

    # Rewrite .list to portable WAV_ROOT/wav32k/<name>
    portable_lines = []
    if list_path.exists():
        for line in list_path.read_text(encoding="utf-8").splitlines():
            parts = line.split("|")
            if len(parts) >= 4:
                portable_lines.append(f"WAV_ROOT/wav32k/{Path(parts[0]).name}|{parts[1]}|{parts[2]}|{parts[3]}")
    portable_list = colab_dir / f"{args.voice}_portable.list"
    portable_list.write_text("\n".join(portable_lines) + "\n", encoding="utf-8")

    with tarfile.open(tar_path, "w:gz") as tf:
        if wav_dir.exists():
            for w in sorted(wav_dir.glob("*.wav")):
                tf.add(w, arcname=f"wav32k/{w.name}")
        tf.add(portable_list, arcname=f"{args.voice}.list")

    colab_code = f'''#!/usr/bin/env python3
"""Self-contained Colab T4/L4 GPT-SoVITS v2ProPlus trainer for voice '{args.voice}'.
Upload '{tar_path.name}' to /content/ then run: python3 {script_path.name}
After training finishes, copy the exported .ckpt and .pth back to ArchSTAR and run:
  python3 train_new_voice.py --voice {args.voice} --stage pack --gpt-ckpt <ckpt> --sovits-pth <pth>
"""
import json, os, subprocess, sys, tarfile
from pathlib import Path

VOICE = {args.voice!r}
EXP = f"{{VOICE}}V2ProPlus"
CT = Path("/content")
REPO = CT / "GPT-SoVITS"
DATA = CT / f"data_{{VOICE}}"
S2_EPOCHS = {args.epochs_s2}
S1_EPOCHS = {args.epochs_s1}

def sh(cmd, cwd=None):
    print("$", cmd, flush=True)
    subprocess.run(cmd, shell=True, cwd=cwd, check=True)

if not REPO.exists():
    sh("git clone --depth 1 https://github.com/RVC-Boss/GPT-SoVITS.git /content/GPT-SoVITS")
    sh("pip install -q huggingface_hub pyyaml==6.0.1 pytorch-lightning==2.4.0 wordsegment x_transformers nltk soundfile")

from huggingface_hub import hf_hub_download, snapshot_download
pm = REPO / "GPT_SoVITS/pretrained_models"
(pm / "v2Pro").mkdir(parents=True, exist_ok=True)
for fn in ("s2Gv2ProPlus.pth", "s2Dv2ProPlus.pth"):
    if not (pm / "v2Pro" / fn).exists():
        hf_hub_download("lj1995/GPT-SoVITS", f"v2Pro/{{fn}}", local_dir=str(pm))
if not (pm / "s1v3.ckpt").exists():
    hf_hub_download("lj1995/GPT-SoVITS", "s1v3.ckpt", local_dir=str(pm))
snapshot_download("lj1995/GPT-SoVITS", allow_patterns=["*hubert*", "*roberta*", "*eres2net*"], local_dir=str(pm))

DATA.mkdir(parents=True, exist_ok=True)
with tarfile.open(CT / "{tar_path.name}") as tf:
    tf.extractall(DATA)
lst = DATA / f"{{VOICE}}_local.list"
lst.write_text((DATA / f"{{VOICE}}.list").read_text().replace("WAV_ROOT", str(DATA)))

# 1a / 1b / 1c
sys.path.insert(0, str(REPO))
os.chdir(REPO)
os.environ["PYTHONPATH"] = str(REPO)
from webui import open1a, open1b
for _ in open1a(str(lst), str(DATA / "wav32k"), EXP, "0", str(pm / "chinese-roberta-wwm-ext-large")): pass
for _ in open1b("v2ProPlus", str(lst), str(DATA / "wav32k"), EXP, "0", str(pm / "chinese-hubert-base")): pass
env = os.environ.copy()
env.update({{
    "inp_text": str(lst), "exp_name": EXP, "i_part": "0", "all_parts": "1",
    "opt_dir": str(REPO / "logs" / EXP),
    "pretrained_s2G": "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth",
    "s2config_path": "GPT_SoVITS/configs/s2v2ProPlus.json",
    "is_half": "True", "_CUDA_VISIBLE_DEVICES": "0",
}})
subprocess.run([sys.executable, "-s", "GPT_SoVITS/prepare_datasets/3-get-semantic.py"], cwd=REPO, env=env, check=True)

s2_cfg = {{
    "train": {{
        "log_interval": 100, "eval_interval": 500, "seed": 1234,
        "epochs": S2_EPOCHS, "learning_rate": 1e-4, "betas": [0.8, 0.99], "eps": 1e-9,
        "batch_size": 8, "fp16_run": True, "lr_decay": 0.999875, "segment_size": 20480,
        "init_lr_ratio": 1, "warmup_epochs": 0, "c_mel": 45, "c_kl": 1.0,
        "text_low_lr_rate": 0.4, "grad_ckpt": False,
        "pretrained_s2G": "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth",
        "pretrained_s2D": "GPT_SoVITS/pretrained_models/v2Pro/s2Dv2ProPlus.pth",
        "if_save_latest": True, "if_save_every_weights": True,
        "save_every_epoch": max(1, S2_EPOCHS // 3), "gpu_numbers": "0", "lora_rank": "128",
    }},
    "data": {{
        "max_wav_value": 32768.0, "sampling_rate": 32000, "filter_length": 2048,
        "hop_length": 640, "win_length": 2048, "n_mel_channels": 128,
        "mel_fmin": 0.0, "mel_fmax": None, "add_blank": True, "n_speakers": 300,
        "cleaned_text": True, "exp_dir": f"logs/{{EXP}}",
    }},
    "model": {{
        "inter_channels": 192, "hidden_channels": 192, "filter_channels": 768,
        "n_heads": 2, "n_layers": 6, "kernel_size": 3, "p_dropout": 0.0,
        "resblock": "1", "resblock_kernel_sizes": [3, 7, 11],
        "resblock_dilation_sizes": [[1, 3, 5]] * 3,
        "upsample_rates": [10, 8, 2, 2, 2], "upsample_initial_channel": 768,
        "upsample_kernel_sizes": [20, 16, 8, 2, 2], "n_layers_q": 3,
        "use_spectral_norm": False, "gin_channels": 1024,
        "semantic_frame_rate": "25hz", "freeze_quantizer": True, "version": "v2ProPlus",
    }},
    "s2_ckpt_dir": f"logs/{{EXP}}", "content_module": "cnhubert",
    "save_weight_dir": "SoVITS_weights_v2ProPlus",
    "name": EXP, "version": "v2ProPlus", "pretrain": None, "resume_step": None,
}}
s2_p = REPO / "configs" / f"s2_{{VOICE}}.json"
s2_p.parent.mkdir(parents=True, exist_ok=True)
s2_p.write_text(json.dumps(s2_cfg, indent=2))
sh(f'"{{sys.executable}}" -u -s GPT_SoVITS/s2_train.py --config "{{s2_p}}"', cwd=REPO)

import yaml
s1_cfg = {{
    "train": {{
        "batch_size": 8, "epochs": S1_EPOCHS, "gradient_accumulation": 4,
        "gradient_clip": 1.0, "precision": "16", "save_every_n_epoch": max(1, S1_EPOCHS // 3),
        "seed": 1234, "exp_name": EXP, "exp_dir": f"logs/{{EXP}}",
        "save_weight_dir": "GPT_weights_v2ProPlus",
        "pretrained_s1": "GPT_SoVITS/pretrained_models/s1v3.ckpt",
        "if_save_every_weights": True,
    }}
}}
s1_p = REPO / "configs" / f"s1_{{VOICE}}.yaml"
s1_p.write_text(yaml.safe_dump(s1_cfg, sort_keys=False))
sh(f'"{{sys.executable}}" -u -s GPT_SoVITS/s1_train.py --config_file "{{s1_p}}"', cwd=REPO)
print("DONE! Weights are in SoVITS_weights_v2ProPlus/ and GPT_weights_v2ProPlus/")
'''
    script_path.write_text(colab_code, encoding="utf-8")
    print(f"[train/colab] Wrote Colab bundle:\n  - {tar_path}\n  - {script_path}", flush=True)
    return script_path


def stage_train(args: argparse.Namespace, work_dir: Path, wav_dir: Path, list_path: Path) -> Tuple[Optional[Path], Optional[Path]]:
    if args.mode == "colab":
        if args.dry_run:
            print(f"[train] DRY-RUN (colab): would bundle {wav_dir} + {list_path} into {work_dir / 'colab_bundle'}")
            return None, None
        _emit_colab_bundle(args, work_dir, wav_dir, list_path)
        mark_stage_done(work_dir, "train_colab")
        return None, None

    gsv_repo = Path(args.gsv_repo).resolve()
    exp = f"{args.voice}V2ProPlus"
    ckpt_meta = work_dir / "trained_ckpts.json"

    if is_stage_done(work_dir, "train", args.force) and ckpt_meta.exists():
        meta = json.loads(ckpt_meta.read_text(encoding="utf-8"))
        print(f"[train] Skipping (already done: S1={meta['gpt_ckpt']}, S2={meta['sovits_pth']})", flush=True)
        return Path(meta["gpt_ckpt"]), Path(meta["sovits_pth"])

    if args.dry_run:
        print(
            f"[train] DRY-RUN (local RTX 3050 6 GB): repo={gsv_repo}, exp={exp}, "
            f"S2 epochs={args.epochs_s2}, S1 epochs={args.epochs_s1}, "
            f"batch={args.batch_size} (OOM auto-halve -> 2 -> 1, grad_ckpt=True)"
        )
        return work_dir / f"{exp}.ckpt", work_dir / f"{exp}.pth"

    if not gsv_repo.exists():
        run_cmd(["git", "clone", "--depth", "1", "https://github.com/RVC-Boss/GPT-SoVITS.git", str(gsv_repo)])
    _link_pretrained_models(gsv_repo)

    py = args.train_python or DEFAULT_PACK_PY
    pm = gsv_repo / "GPT_SoVITS" / "pretrained_models"
    if not (pm / "v2Pro" / "s2Dv2ProPlus.pth").exists():
        run_cmd([
            py, "-c",
            f"from huggingface_hub import hf_hub_download; "
            f"hf_hub_download('lj1995/GPT-SoVITS', 'v2Pro/s2Dv2ProPlus.pth', local_dir={str(pm)!r})"
        ])

    # 1a / 1b / 1c feature extraction
    feat_code = f"""
import os, subprocess, sys
now_dir = {str(gsv_repo)!r}
os.chdir(now_dir); sys.path.insert(0, now_dir)
os.environ["PYTHONPATH"] = now_dir
os.environ["_CUDA_VISIBLE_DEVICES"] = "0"
from webui import open1a, open1b
for _ in open1a({str(list_path)!r}, {str(wav_dir)!r}, {exp!r}, "0", {str(pm / "chinese-roberta-wwm-ext-large")!r}): pass
for _ in open1b("v2ProPlus", {str(list_path)!r}, {str(wav_dir)!r}, {exp!r}, "0", {str(pm / "chinese-hubert-base")!r}): pass
env = os.environ.copy()
env.update({{
    "inp_text": {str(list_path)!r}, "exp_name": {exp!r}, "i_part": "0", "all_parts": "1",
    "opt_dir": {str(gsv_repo / "logs" / exp)!r},
    "pretrained_s2G": "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth",
    "s2config_path": "GPT_SoVITS/configs/s2v2ProPlus.json",
    "is_half": "True", "_CUDA_VISIBLE_DEVICES": "0", "PYTHONPATH": now_dir,
}})
subprocess.run([sys.executable, "-s", "GPT_SoVITS/prepare_datasets/3-get-semantic.py"], cwd=now_dir, env=env, check=True)
"""
    feat_script = work_dir / "run_1abc.py"
    feat_script.write_text(feat_code, encoding="utf-8")
    run_cmd([py, str(feat_script)], cwd=gsv_repo)

    def run_oom_guarded(make_cmd, start_batch: int, label: str) -> None:
        b = max(1, start_batch)
        for _ in range(4):
            cmd = make_cmd(b)
            r = run_cmd(cmd, cwd=gsv_repo, check=False)
            combined = (r.stdout or "") + (r.stderr or "")
            if "CUDA out of memory" in combined or "OutOfMemoryError" in combined:
                if b == 1:
                    raise RuntimeError(f"{label} OOM even at batch=1")
                b = max(1, b // 2)
                print(f"[train] {label} CUDA OOM -> retrying with batch_size={b}", flush=True)
                continue
            if r.returncode != 0:
                raise RuntimeError(f"{label} failed (rc={r.returncode})")
            return
        raise RuntimeError(f"{label} exhausted OOM retries")

    # S2 training (RTX 3050 6 GB safe: fp16 + grad_ckpt=True + auto-halving batch)
    def make_s2_cmd(batch: int) -> List[str]:
        s2_cfg = {
            "train": {
                "log_interval": 100, "eval_interval": 500, "seed": 1234,
                "epochs": args.epochs_s2, "learning_rate": 1e-4, "betas": [0.8, 0.99], "eps": 1e-9,
                "batch_size": batch, "fp16_run": True, "lr_decay": 0.999875, "segment_size": 20480,
                "init_lr_ratio": 1, "warmup_epochs": 0, "c_mel": 45, "c_kl": 1.0,
                "text_low_lr_rate": 0.4, "grad_ckpt": True,
                "pretrained_s2G": "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth",
                "pretrained_s2D": "GPT_SoVITS/pretrained_models/v2Pro/s2Dv2ProPlus.pth",
                "if_save_latest": True, "if_save_every_weights": True,
                "save_every_epoch": max(1, args.epochs_s2 // 3), "gpu_numbers": "0", "lora_rank": "64",
            },
            "data": {
                "max_wav_value": 32768.0, "sampling_rate": 32000, "filter_length": 2048,
                "hop_length": 640, "win_length": 2048, "n_mel_channels": 128,
                "mel_fmin": 0.0, "mel_fmax": None, "add_blank": True, "n_speakers": 300,
                "cleaned_text": True, "exp_dir": f"logs/{exp}",
            },
            "model": {
                "inter_channels": 192, "hidden_channels": 192, "filter_channels": 768,
                "n_heads": 2, "n_layers": 6, "kernel_size": 3, "p_dropout": 0.0,
                "resblock": "1", "resblock_kernel_sizes": [3, 7, 11],
                "resblock_dilation_sizes": [[1, 3, 5]] * 3,
                "upsample_rates": [10, 8, 2, 2, 2], "upsample_initial_channel": 768,
                "upsample_kernel_sizes": [20, 16, 8, 2, 2], "n_layers_q": 3,
                "use_spectral_norm": False, "gin_channels": 1024,
                "semantic_frame_rate": "25hz", "freeze_quantizer": True, "version": "v2ProPlus",
            },
            "s2_ckpt_dir": f"logs/{exp}", "content_module": "cnhubert",
            "save_weight_dir": "SoVITS_weights_v2ProPlus",
            "name": exp, "version": "v2ProPlus", "pretrain": None, "resume_step": None,
        }
        p = work_dir / f"s2_{args.voice}.json"
        p.write_text(json.dumps(s2_cfg, indent=2), encoding="utf-8")
        return [py, "-u", "-s", "GPT_SoVITS/s2_train.py", "--config", str(p)]

    run_oom_guarded(make_s2_cmd, args.batch_size, f"S2({args.voice})")

    # S1 training
    def make_s1_cmd(batch: int) -> List[str]:
        s1_yaml = (
            "train:\n"
            f"  batch_size: {batch}\n"
            f"  epochs: {args.epochs_s1}\n"
            "  gradient_accumulation: 4\n"
            "  gradient_clip: 1.0\n"
            "  precision: '16'\n"
            f"  save_every_n_epoch: {max(1, args.epochs_s1 // 3)}\n"
            "  seed: 1234\n"
            f"  exp_name: {exp}\n"
            f"  exp_dir: logs/{exp}\n"
            "  save_weight_dir: GPT_weights_v2ProPlus\n"
            "  pretrained_s1: GPT_SoVITS/pretrained_models/s1v3.ckpt\n"
            "  if_save_every_weights: true\n"
        )
        p = work_dir / f"s1_{args.voice}.yaml"
        p.write_text(s1_yaml, encoding="utf-8")
        return [py, "-u", "-s", "GPT_SoVITS/s1_train.py", "--config_file", str(p)]

    run_oom_guarded(make_s1_cmd, args.batch_size, f"S1({args.voice})")

    s1_files = sorted((gsv_repo / "GPT_weights_v2ProPlus").glob(f"{exp}*.ckpt"))
    s2_files = sorted((gsv_repo / "SoVITS_weights_v2ProPlus").glob(f"{exp}*.pth"))
    if not s1_files or not s2_files:
        raise RuntimeError(f"Training completed but checkpoints not found for {exp}")
    gpt_ckpt, sovits_pth = s1_files[-1], s2_files[-1]
    ckpt_meta.write_text(json.dumps({"gpt_ckpt": str(gpt_ckpt), "sovits_pth": str(sovits_pth)}, indent=2))
    mark_stage_done(work_dir, "train")
    return gpt_ckpt, sovits_pth


def stage_pack(args: argparse.Namespace, out_dir: Path, gpt_ckpt: Path, sovits_pth: Path,
               ref_wav: Path, ref_text: str) -> None:
    prep_sh = ENGINE_ROOT / "scripts" / "prep_voice_assets.sh"
    if not prep_sh.is_file():
        raise FileNotFoundError(f"Missing packer script: {prep_sh}")

    cmd = [
        "bash", str(prep_sh),
        args.voice,
        str(gpt_ckpt),
        str(sovits_pth),
        str(ref_wav),
        str(out_dir),
        args.pack_python,
        str(DEFAULT_GSV_CACHE),
    ]
    run_cmd(cmd, cwd=ENGINE_ROOT, dry_run=args.dry_run)

    expected = [
        out_dir / f"{args.voice}_t2s_q8_0.gguf",
        out_dir / f"{args.voice}_sovits_mixed.gguf",
        out_dir / f"{args.voice}_ref.bin",
        out_dir / f"{args.voice}_ge.bin",
    ]
    if not args.dry_run:
        sums = []
        for f in expected:
            if not f.is_file():
                raise RuntimeError(f"Expected packed asset missing: {f}")
            sums.append(f"{sha256_file(f)}  {f.name}")
        (out_dir / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8")
        print(f"[pack] Verified all 4 native assets + wrote {out_dir / 'SHA256SUMS.txt'}", flush=True)

    print("\n=== Ready for starlight_tts_ggml (v8.6+) ===", flush=True)
    print(
        f'  --voice {args.voice}:'
        f'{out_dir / f"{args.voice}_t2s_q8_0.gguf"}:'
        f'{out_dir / f"{args.voice}_sovits_mixed.gguf"}:'
        f'{out_dir / f"{args.voice}_ref.bin"}:'
        f'{out_dir / f"{args.voice}_ge.bin"}:'
        f'"{ref_text}"',
        flush=True,
    )


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="End-to-end voice trainer & native GGUF packer for starlight-gsv2-ggml (v8.6+)."
    )
    p.add_argument("--voice", required=True, help="Short lowercase voice ID (e.g. alice)")
    p.add_argument("--audio-dir", help="Directory containing raw voice audio files")
    p.add_argument("--lang", default="en", choices=["en", "zh", "ja", "ko"], help="Primary language (default: en)")
    p.add_argument("--stage", default="all", choices=["prep", "asr", "ref", "train", "pack", "all"],
                   help="Pipeline stage to run (default: all)")
    p.add_argument("--mode", default="local", choices=["local", "colab"],
                   help="Training mode: local RTX 3050 6 GB or colab bundle export (default: local)")
    p.add_argument("--ref-wav", help="Optional explicit 4-8s reference WAV for SREF + SGE1")
    p.add_argument("--ref-text", default="", help="Optional transcript for --ref-wav")
    p.add_argument("--out-dir", help="Output directory for packed GGUF/bin assets (default: Data Storage/models/tts_<voice>)")
    p.add_argument("--work-dir", help="Working directory for normalized WAVs, .list, and configs (default: <out-dir>/work)")
    p.add_argument("--gsv-repo", default=str(DATA_ROOT / "GPT-SoVITS"), help="Local GPT-SoVITS checkout path")
    p.add_argument("--train-python", default=DEFAULT_PACK_PY, help="Python executable for ASR & training")
    p.add_argument("--pack-python", default=DEFAULT_PACK_PY, help="Python executable for GGUF packing")
    p.add_argument("--whisper-model", default="large-v3", help="faster-whisper model name (default: large-v3)")
    p.add_argument("--epochs-s1", type=int, default=15, help="T2S (S1) training epochs (default: 15)")
    p.add_argument("--epochs-s2", type=int, default=12, help="SoVITS (S2) training epochs (default: 12)")
    p.add_argument("--batch-size", type=int, default=4, help="Initial batch size with OOM auto-halving (default: 4)")
    p.add_argument("--gpt-ckpt", help="Explicit S1 .ckpt path for --stage pack")
    p.add_argument("--sovits-pth", help="Explicit S2 .pth path for --stage pack")
    p.add_argument("--force", action="store_true", help="Re-run completed stages")
    p.add_argument("--dry-run", action="store_true", help="Print planned actions without executing")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    if not re.fullmatch(r"[a-z0-9_]+", args.voice):
        print("ERROR: --voice must match [a-z0-9_]+ (lowercase letters, digits, underscore)", file=sys.stderr)
        return 2

    out_dir = Path(args.out_dir).resolve() if args.out_dir else (DATA_ROOT / "models" / f"tts_{args.voice}")
    work_dir = Path(args.work_dir).resolve() if args.work_dir else (out_dir / "work")
    wav_dir = work_dir / "wav32k"
    list_path = work_dir / f"{args.voice}.list"

    print(f"=== starlight-gsv2-ggml Voice Trainer | voice={args.voice} stage={args.stage} mode={args.mode} ===", flush=True)
    print(f"out_dir={out_dir} | work_dir={work_dir}", flush=True)

    run_stages = ["prep", "asr", "ref", "train", "pack"] if args.stage == "all" else [args.stage]
    ref_wav = Path(args.ref_wav).resolve() if args.ref_wav else (wav_dir / f"{args.voice}_ref.wav")
    ref_text = args.ref_text
    gpt_ckpt = Path(args.gpt_ckpt).resolve() if args.gpt_ckpt else None
    sovits_pth = Path(args.sovits_pth).resolve() if args.sovits_pth else None

    if "prep" in run_stages:
        wav_dir = stage_prep(args, work_dir)
    if "asr" in run_stages:
        list_path = stage_asr(args, work_dir, wav_dir)
    if "ref" in run_stages:
        ref_wav, ref_text = stage_ref(args, work_dir, wav_dir, list_path)
    if "train" in run_stages:
        t_gpt, t_sov = stage_train(args, work_dir, wav_dir, list_path)
        gpt_ckpt = gpt_ckpt or t_gpt
        sovits_pth = sovits_pth or t_sov
        if args.mode == "colab" and "pack" in run_stages:
            print("[all] Colab bundle exported. Run --stage pack once your Colab .ckpt/.pth are downloaded.", flush=True)
            return 0
    if "pack" in run_stages:
        if not gpt_ckpt or not sovits_pth:
            meta_p = work_dir / "trained_ckpts.json"
            if meta_p.exists():
                m = json.loads(meta_p.read_text(encoding="utf-8"))
                gpt_ckpt = gpt_ckpt or Path(m["gpt_ckpt"])
                sovits_pth = sovits_pth or Path(m["sovits_pth"])
        if not args.ref_wav and (work_dir / "ref_choice.json").exists():
            rm = json.loads((work_dir / "ref_choice.json").read_text(encoding="utf-8"))
            ref_wav = Path(rm["ref_wav"])
            ref_text = ref_text or rm.get("ref_text", "")
        if not gpt_ckpt or not sovits_pth:
            print("ERROR: --gpt-ckpt and --sovits-pth are required for --stage pack (or run --stage train first).", file=sys.stderr)
            return 2
        stage_pack(args, out_dir, gpt_ckpt, sovits_pth, ref_wav, ref_text)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
