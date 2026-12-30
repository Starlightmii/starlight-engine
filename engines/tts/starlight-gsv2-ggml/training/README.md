# Voice Training Pipeline for `starlight-gsv2-ggml` (v8.6+)

`train_new_voice.py` turns a folder of raw voice clips into the 4 native assets required by `starlight_tts_ggml`:
- `<voice>_t2s_q8_0.gguf` (T2S GPT, `Q8_0`)
- `<voice>_sovits_mixed.gguf` (SoVITS v2ProPlus + HiFi-GAN, mixed `F16/F32`)
- `<voice>_ref.bin` (`SREF` reference cache)
- `<voice>_ge.bin` (`SGE1` 6 KB speaker/style embedding)

All outputs default to `/run/media/starlight/Data Storage/starlight-native-build/models/tts_<voice>` so `/` stays clean.

## 1. Full Local Run (RTX 3050 6 GB)

```bash
python3 training/train_new_voice.py \
  --voice alice \
  --audio-dir "/path/to/raw_alice_clips" \
  --lang en
```

- Automatically normalizes audio (`32 kHz` mono PCM16, `40 Hz` HPF, DC removal, `-20 LUFS`) and slices long files into `3–12s` clips.
- Preserves sidecar `.txt`/`.lab` transcripts or existing `.list` files; transcribes any remaining clips via `faster-whisper`.
- Auto-picks the cleanest `4–8s` reference clip (or pass `--ref-wav` + `--ref-text`).
- Runs GPT-SoVITS v2ProPlus (`1a`/`1b`/`1c` + S2 + S1) with `fp16`, gradient checkpointing, and automatic batch-size halving (`4 → 2 → 1`) on CUDA OOM.
- Automatically packs all 4 native GGUF/bin files via `scripts/prep_voice_assets.sh`, writes `SHA256SUMS.txt`, and prints the exact `--voice` CLI flag.

## 2. Colab T4/L4 Offload + Local Native Pack

Prepare dataset & export a self-contained Colab bundle:
```bash
python3 training/train_new_voice.py \
  --voice alice \
  --audio-dir "/path/to/raw_alice_clips" \
  --mode colab
```
Upload `<out-dir>/work/colab_bundle/alice_dataset.tar.gz` and run `colab_train_alice.py` in Colab. Once you download the trained `.ckpt` and `.pth`, pack them directly into native `starlight-gsv2-ggml` assets:
```bash
python3 training/train_new_voice.py \
  --voice alice \
  --stage pack \
  --gpt-ckpt /path/to/aliceV2ProPlus-e15.ckpt \
  --sovits-pth /path/to/aliceV2ProPlus_e12.pth \
  --ref-wav /path/to/alice_ref.wav \
  --ref-text "Exact transcript of the reference clip."
```

## 3. Preview Without Running

```bash
python3 training/train_new_voice.py --voice alice --audio-dir /path/to/clips --dry-run
```
