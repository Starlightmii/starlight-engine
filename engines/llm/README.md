# Local LLM (MiniCPM5-1B)

GPU-accelerated MiniCPM5-1B-Q4_K_M via system llama.cpp-cuda.

## Run
```bash
./run.sh                              # start on :8081 with full GPU offload
```

## Manual flags
- `-m` — model path
- `-ngl 99` — full GPU offload (all layers)
- `-c 4096` — context size
- `-t 4` — CPU threads
- `--cont-batching` — continuous batching

## VRAM
- ~780 MB GPU
- ~1.1 GB CPU (negligible)

## Latency
- ~0.24s for 30 tokens (vs ~2.2s on CPU)
- ~315 tokens/sec prompt eval
- ~166 tokens/sec generation

## Version
- llama.cpp b10433 (CUDA build) — installed via `paru -S llama.cpp-cuda`
- Old: b10417 (CPU-only, pre-CUDA install)
