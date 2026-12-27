# Starlight Native C++20 / CUDA Starter Kit

Compiled drop-in native components + TensorRT CUDA build scripts for `ArchSTAR` (RTX 3050 6GB SM 8.6).

## Included
- `src/starlight_asr_native.cpp` (`bin/starlight-asr-native` pre-compiled x86_64): Drop-in `:8780` HTTP server wrapping `transcribe-cli` (Granite GGUF). Replaces the ~146 MiB Python FastAPI ASR server with a ~60 KB C++20 binary (<2 MiB RSS).
- `src/starlight_vad_gate.cpp` (`bin/starlight-vad-gate` pre-compiled x86_64): Zero-Python C++20 streaming VAD gate linked dynamically to `~/.local/share/dusky_model/lib/libdusky_vad.so` (`0.30%` of 1 core).
- `scripts/build_tts_trt_v2proplus.sh`: Exports your `v2ProPlus` `qiqi_web` / `hu_tao_web` checkpoints to 9-stage ONNX -> **Mixed-Precision FP16 (keeping sensitive SoVITS acoustic ops in FP32 to prevent FlashInfer/FP16 quality loss)** -> TensorRT CUDA `.engine`s (`--shape_profile small` for 6 GB VRAM).
- `scripts/build_all.sh` & `scripts/run_native_stack.sh`: One-command rebuild and single-script launcher.

## Quick Start on ArchSTAR
```bash
unzip starlight-native-cuda-kit.zip -d ~/Projects/starlight-native-cuda-kit
cd ~/Projects/starlight-native-cuda-kit
chmod +x scripts/*.sh
./scripts/build_all.sh
./scripts/build_tts_trt_v2proplus.sh qiqi
./scripts/build_tts_trt_v2proplus.sh hutao
```

## Original Quality Sampling Defaults (from `starlightmii/moonlight-tts-qiqi` & `mi`)
- **Qiqi (Moonlight):** `top_k=8`, `top_p=0.9`, `temperature=0.9`, `repetition_penalty=1.2`, `speed_factor=1.0`
- **Hu Tao (Zero Two / Mi):** `top_k=5`, `top_p=0.9`, `temperature=0.9`, `repetition_penalty=1.2`, `speed_factor=1.15`
