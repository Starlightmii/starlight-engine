#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mkdir -p "$ROOT/bin"

echo ">>> Compiling starlight-asr-native (C++20)..."
g++ -O3 -std=c++20 -pthread -Wall -Wextra "$ROOT/src/starlight_asr_native.cpp" -o "$ROOT/bin/starlight-asr-native"

echo ">>> Compiling starlight-vad-gate (C++20)..."
g++ -O3 -std=c++20 -Wall -Wextra "$ROOT/src/starlight_vad_gate.cpp" -ldl -o "$ROOT/bin/starlight-vad-gate"

ls -lh "$ROOT/bin/"
echo ">>> Native C++20 binaries built. Next, run: ./scripts/build_tts_trt_v2proplus.sh qiqi"
