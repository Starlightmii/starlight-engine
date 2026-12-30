#!/usr/bin/env bash
# build_arch_cuda.sh — Build starlight-gsv2-ggml (v8.7) with native CUDA + CUDA Graphs (RTX 3050 SM 8.6)
# Keeps all build artifacts on Data Storage so / stays clean.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD_ROOT="${BUILD_ROOT:-/run/media/starlight/Data Storage/starlight-native-build/gsv2-ggml-build}"
mkdir -p "$BUILD_ROOT" "$ROOT/third_party"

if [ ! -d "$ROOT/third_party/ggml" ]; then
  git clone --depth 1 https://github.com/ggml-org/ggml.git "$ROOT/third_party/ggml"
fi

cmake -S "$ROOT" -B "$BUILD_ROOT" \
  -DCMAKE_BUILD_TYPE=Release \
  -DSTARLIGHT_CUDA=ON \
  -DGGML_CUDA=ON \
  -DGGML_CUDA_GRAPHS=ON \
  -DCMAKE_CUDA_ARCHITECTURES=86 \
  -DCMAKE_CUDA_COMPILER=/opt/cuda/bin/nvcc

cmake --build "$BUILD_ROOT" -j"$(nproc)" --target t2s_ggml sovits_ggml starlight_tts_ggml

echo "=== Built starlight-gsv2-ggml (CUDA SM 8.6 + CUDA Graphs) ==="
ls -lh "$BUILD_ROOT/t2s_ggml" "$BUILD_ROOT/sovits_ggml" "$BUILD_ROOT/starlight_tts_ggml"
