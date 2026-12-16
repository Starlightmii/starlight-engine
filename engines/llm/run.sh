#!/usr/bin/env bash
# Keep the persistent CUDA JIT cache off the root filesystem.
set -e
data="/run/media/starlight/Data Storage"
mountpoint -q "$data" || { echo "Spark model volume is not mounted" >&2; exit 1; }
export CUDA_CACHE_MAXSIZE=2147483648
export CUDA_CACHE_PATH="$data/.nv_compute_cache"
mkdir -p -- "$CUDA_CACHE_PATH"
# DSpark speculative decoding (Lite draft) on the Nano-27pc target: 100% GPU
# for both weights and draft, no CPU layer offloading (which hurts tok/s).
# --alias and the reasoning flags are retained from the previous launcher:
# the service warmup requires the spark-x2.6-4b model id, and the voice path
# expects deepseek-format reasoning_content.
exec "/run/media/starlight/Data Storage/builds/llama-dspark/build-cuda/bin/llama-server" \
  -m /opt/starlight-venvs/models/model-Paretrix-Nano-27pc.gguf \
  -md "/opt/starlight-venvs/models/dspark-lite32K-Paretrix-Balanced.gguf" \
  --alias spark-x2.6-4b \
  --spec-type draft-dspark \
  --spec-draft-sampling greedy \
  --spec-draft-n-max 4 \
  --spec-draft-p-min 0 \
  -ngl 999 \
  -ngld 999 \
  -fa on \
  -ctk q5_1 \
  -ctv q5_1 \
  -ctkd q5_1 \
  -ctvd q5_1 \
  -c 8192 \
  -b 256 \
  -ub 128 \
  -np 1 \
  -t 4 \
  --jinja \
  --host 127.0.0.1 \
  --port 8081 \
  --cont-batching \
  --reasoning auto \
  --reasoning-format deepseek \
  --reasoning-preserve \
  "$@"
