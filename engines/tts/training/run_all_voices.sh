#!/bin/bash
# OmniVoice LoRA finetune — ALL VOICES (Qiqi + Mi + Zero Two) on original studio audio.
# Max quality: lr 5e-5, 2000 steps, bf16, grad ckpt, resume-safe checkpoints every 200 steps.
# Stages: 0=tokenize audio->shards, 1=train LoRA, 2=merge adapter.
set -euo pipefail

stage=${1:-0}
stop_stage=${2:-1}

DIR="$(cd "$(dirname "$0")" && pwd)"
PY=/opt/starlight-venvs/omnivoice-env/bin/python
TRAIN_JSONL="$DIR/data/all_voices_train.jsonl"
DEV_JSONL="$DIR/data/all_voices_dev.jsonl"
TOKEN_DIR="$DIR/tokens/all_voices"
TOKENIZER_PATH=/opt/starlight-venvs/models/OmniVoice/audio_tokenizer
TRAIN_CONFIG="$DIR/config/train_config_all_voices.json"
DATA_CONFIG="$DIR/config/data_config_all_voices.json"
OUTPUT_DIR="$DIR/exp/all_voices_lora"

export PYTHONUNBUFFERED=1
export OPENBLAS_NUM_THREADS=1
export MALLOC_ARENA_MAX=2
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True,max_split_size_mb:512
unset PYTHONPATH

# Stage 0: tokenize audio into WebDataset shards
if [ "$stage" -le 0 ] && [ "$stop_stage" -ge 0 ]; then
    echo "=== Stage 0: tokenizing audio ==="
    for split in train dev; do
        if [ "$split" = "train" ]; then JSONL="$TRAIN_JSONL"; else JSONL="$DEV_JSONL"; fi
        [ -f "$JSONL" ] || { echo "skip $split (no $JSONL)"; continue; }
        CUDA_VISIBLE_DEVICES=0 "$PY" -m omnivoice.scripts.extract_audio_tokens \
            --input_jsonl "$JSONL" \
            --tar_output_pattern "$TOKEN_DIR/$split/audios/shard-%06d.tar" \
            --jsonl_output_pattern "$TOKEN_DIR/$split/txts/shard-%06d.jsonl" \
            --tokenizer_path "$TOKENIZER_PATH" \
            --min_num_shards 1 --nj_per_gpu 1 --loader_workers 2
    done
fi

# Stage 1: LoRA training (resume-safe: re-run picks up from last checkpoint if
# resume_from_checkpoint is set in the config, or pass RESUME=<ckpt-dir> env)
if [ "$stage" -le 1 ] && [ "$stop_stage" -ge 1 ]; then
    echo "=== Stage 1: LoRA training ==="
    CUDA_VISIBLE_DEVICES=0 "$PY" -m accelerate.commands.launch \
        --gpu_ids 0 --num_processes 1 --mixed_precision bf16 \
        -m omnivoice.cli.train \
        --train_config "$TRAIN_CONFIG" \
        --data_config "$DATA_CONFIG" \
        --output_dir "$OUTPUT_DIR"
fi

echo "=== done (stage $stage..$stop_stage) ==="
