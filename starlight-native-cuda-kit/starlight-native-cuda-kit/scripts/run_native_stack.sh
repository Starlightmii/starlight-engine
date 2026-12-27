#!/usr/bin/env bash
# Single-script launcher for Starlight's compiled native C++20/CUDA stack
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export LD_LIBRARY_PATH="${HOME}/.local/share/dusky_model/lib:${LD_LIBRARY_PATH:-}"

echo ">>> Starting starlight-asr-native on :8780..."
"$ROOT/bin/starlight-asr-native" --port 8780 --threads 4 &
ASR_PID=$!
trap 'kill $ASR_PID 2>/dev/null || true' EXIT

sleep 0.3
curl -fsS http://127.0.0.1:8780/health/live && echo ""
curl -fsS http://127.0.0.1:8780/health/ready && echo ""
echo ">>> Native stack running (ASR PID=$ASR_PID). Press Ctrl+C to stop."
wait $ASR_PID
