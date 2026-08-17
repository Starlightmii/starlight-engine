#!/usr/bin/env bash
# Starlight LLM launcher — uses system llama.cpp-cuda b10433 (GPU)
exec /usr/bin/llama-server \
  -m "/run/media/starlight/Data Storage/Models/MiniCPM5-1B-Q4_K_M.gguf" \
  -ngl 99 \
  -c 4096 \
  -t 4 \
  --port 8081 \
  --host 127.0.0.1 \
  --cont-batching "$@"
