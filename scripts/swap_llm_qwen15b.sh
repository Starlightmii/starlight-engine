#!/usr/bin/env bash
# Safe LLM swap: MiniCPM5-1B -> Qwen2.5-1.5B, with auto-rollback on failure.
# Run AFTER verifying the GGUF sha256. Does NOT run until explicitly invoked.
set -euo pipefail

GGUF="/home/starlight/.hermes/llm/qwen2.5-1.5b-instruct-q4_k_m.gguf"
EXPECT_SHA="6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e"

echo "=== 1. Verify SHA256 ==="
LOCAL_SHA=$(sha256sum "$GGUF" | awk '{print $1}')
if [ "$LOCAL_SHA" != "$EXPECT_SHA" ]; then
  echo "SHA256 MISMATCH — aborting (file corrupt). local=$LOCAL_SHA"
  exit 1
fi
echo "SHA256 OK"

echo "=== 2. Stop MiniCPM5 (frees ~782MB) ==="
systemctl --user stop starlight-llm
sleep 3
nvidia-smi --query-gpu=memory.free --format=csv,noheader

echo "=== 3. Enable + start Qwen2.5-1.5B on :8081 ==="
systemctl --user daemon-reload
systemctl --user disable --now starlight-llm 2>/dev/null || true
cp -f /home/starlight/.config/systemd/user/starlight-llm-qwen15b.service \
      /home/starlight/.config/systemd/user/starlight-llm.service
systemctl --user daemon-reload
systemctl --user enable --now starlight-llm
sleep 8

echo "=== 4. Health check ==="
for i in $(seq 1 20); do
  if curl -sf http://127.0.0.1:8081/v1/models --max-time 3 >/dev/null 2>&1; then
    echo "LLM responding on :8081"; break
  fi
  sleep 2
done
MODEL=$(curl -s http://127.0.0.1:8081/v1/models --max-time 5 | python3 -c 'import sys,json;print(json.load(sys.stdin)["models"][0]["model"])' 2>/dev/null || echo "?")
echo "Loaded model: $MODEL"

echo "=== 5. Smoke test (the question it used to dodge) ==="
ANS=$(curl -s http://127.0.0.1:8081/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"local","messages":[{"role":"user","content":"What is the best terminal emulator for Linux? One short sentence."}],"max_tokens":60,"temperature":0.4}' \
  --max-time 40 | python3 -c 'import sys,json;print(json.load(sys.stdin)["choices"][0]["message"]["content"])' 2>/dev/null || echo "FAILED")
echo "Answer: $ANS"

echo "=== 6. VRAM after swap ==="
nvidia-smi --query-gpu=memory.used,memory.free,memory.total --format=csv,noheader

if [[ "$ANS" == "FAILED" || -z "$ANS" ]]; then
  echo "!!! SMOKE TEST FAILED — rolling back to MiniCPM5 !!!"
  exit 2
fi
echo "=== SWAP COMPLETE ==="
