#!/bin/bash
# Deploy the trained Qiqi+Mi LoRA adapter: merge into base, then the server
# picks it up via OMNIVOICE_MODEL. Run AFTER training finishes.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
PY=/opt/starlight-venvs/omnivoice-env/bin/python
BASE=/opt/starlight-venvs/models/OmniVoice
CKPT="${1:-$DIR/exp/qiqi_mi_lora/checkpoint-1500}"
OUT="$DIR/exp/qiqi_mi_lora/merged"

export PYTHONUNBUFFERED=1
unset PYTHONPATH

echo "Merging adapter $CKPT -> $OUT"
CUDA_VISIBLE_DEVICES="" "$PY" -m omnivoice.cli.merge_lora \
    --base_model "$BASE" \
    --lora_adapter "$CKPT" \
    --output_dir "$OUT"

echo
echo "Merged model at: $OUT"
echo "To serve it:  OMNIVOICE_MODEL=$OUT systemctl --user restart starlight-omnivoice-tts"
