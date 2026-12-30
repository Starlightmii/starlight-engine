#!/usr/bin/env bash
# prep_voice_assets.sh — Pack all native ggml v8.7 assets for a GPT-SoVITS v2ProPlus voice
# Usage:
#   ./scripts/prep_voice_assets.sh <voice_name> <gpt.ckpt> <sovits.pth> <ref.wav> <out_dir> [python_bin] [models_dir]
set -euo pipefail

VOICE="${1:?Usage: $0 <voice> <gpt.ckpt> <sovits.pth> <ref.wav> <out_dir> [python_bin] [models_dir]}"
GPT_CKPT="${2:?missing gpt.ckpt}"
SOVITS_PTH="${3:?missing sovits.pth}"
REF_WAV="${4:?missing ref.wav}"
OUT_DIR="${5:?missing out_dir}"
PY="${6:-/opt/starlight-venvs/gsv-tts-lite-env/bin/python}"
MODELS_DIR="${7:-${GSV_MODELS_DIR:-$HOME/.cache/gsv}}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
mkdir -p "$OUT_DIR"

echo "=== [1/4] Packing T2S GPT Q8_0 GGUF ($VOICE) ==="
"$PY" "$ROOT_DIR/tools/pack_t2s_gguf.py" \
  --ckpt "$GPT_CKPT" \
  --out "$OUT_DIR/${VOICE}_t2s_q8_0.gguf"

echo "=== [2/4] Packing SoVITS Mixed F16/F32 GGUF ($VOICE) ==="
"$PY" "$ROOT_DIR/tools/pack_sovits_gguf.py" \
  --pth "$SOVITS_PTH" \
  --out "$OUT_DIR/${VOICE}_sovits_mixed.gguf"

echo "=== [3/4] Extracting SREF ref cache ($VOICE) ==="
"$PY" "$ROOT_DIR/tools/extract_ref_cache.py" \
  --sovits-pth "$SOVITS_PTH" \
  --models-dir "$MODELS_DIR" \
  --ref-wav "$REF_WAV" \
  --out "$OUT_DIR/${VOICE}_ref.bin"

echo "=== [4/4] Extracting 6 KB SGE1 speaker/style cache ($VOICE) ==="
"$PY" "$ROOT_DIR/tools/extract_ge_cache.py" \
  --pth "$SOVITS_PTH" \
  --ref-bin "$OUT_DIR/${VOICE}_ref.bin" \
  --out "$OUT_DIR/${VOICE}_ge.bin"

(
  cd "$OUT_DIR"
  sha256sum "${VOICE}_t2s_q8_0.gguf" "${VOICE}_sovits_mixed.gguf" "${VOICE}_ref.bin" "${VOICE}_ge.bin" > SHA256SUMS.txt
)

echo "=== Done! Assets + SHA256SUMS.txt for '$VOICE' in $OUT_DIR ==="
ls -lh "$OUT_DIR/${VOICE}_t2s_q8_0.gguf" \
       "$OUT_DIR/${VOICE}_sovits_mixed.gguf" \
       "$OUT_DIR/${VOICE}_ref.bin" \
       "$OUT_DIR/${VOICE}_ge.bin" \
       "$OUT_DIR/SHA256SUMS.txt"
