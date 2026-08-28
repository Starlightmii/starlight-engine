#!/bin/bash
# Merge the all-voices LoRA checkpoint and deploy it as the live OmniVoice model.
# Usage: ./deploy_all_voices.sh [checkpoint-dir]
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
PY=/opt/starlight-venvs/omnivoice-env/bin/python
BASE=/opt/starlight-venvs/models/OmniVoice
CKPT="${1:-$(ls -d "$DIR"/exp/all_voices_lora/checkpoint-* 2>/dev/null | sort -t- -k2 -n | tail -1)}"
OUT=/opt/starlight-venvs/models/OmniVoice-all-voices-lora

[ -n "$CKPT" ] || { echo "No checkpoint found"; exit 1; }
echo "Merging checkpoint: $CKPT"
echo "Output: $OUT"

export PYTHONUNBUFFERED=1
unset PYTHONPATH

CUDA_VISIBLE_DEVICES="" "$PY" "$DIR/merge_lora_full.py" \
    --base "$BASE" \
    --checkpoint "$CKPT" \
    --out "$OUT"

echo
echo "=== Deploying ==="
# Update the service unit to point at the new merged model
mkdir -p ~/.config/systemd/user/starlight-omnivoice-tts.service.d
cat > ~/.config/systemd/user/starlight-omnivoice-tts.service.d/model.conf <<EOF
[Service]
Environment="OMNIVOICE_MODEL=$OUT"
EOF
systemctl --user daemon-reload
echo "Service configured with OMNIVOICE_MODEL=$OUT"
echo "Restart with: systemctl --user restart starlight-omnivoice-tts.service"
