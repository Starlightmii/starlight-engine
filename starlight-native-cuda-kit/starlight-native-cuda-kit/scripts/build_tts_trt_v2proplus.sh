#!/usr/bin/env bash
# Builds FP16/FP32-mixed TensorRT CUDA engines for Starlight's GPT-SoVITS v2ProPlus voices
# (qiqi / moonlight & hu_tao / zero_two) on RTX 3050 6GB (Ampere SM 8.6).
# Keeps sensitive SoVITS ops (InstanceNormalization, Resize, Mean, Sum, Exp) in FP32
# to preserve original GPT-SoVITS audio quality without FlashInfer/blanket-FP16 artifacts.
set -euo pipefail

VOICE="${1:-qiqi}"  # qiqi | hutao
WORK_DIR="${HOME}/.local/share/starlight-native/tts_build"
OUT_DIR="${HOME}/.local/share/starlight-native/models/tts_${VOICE}"
ANIFLIVE_DIR="${WORK_DIR}/AnifLive-TTS"
MOONLIGHT_DIR="${HOME}/.hermes/moonlight-tts/GPT_SoVITS"

mkdir -p "$WORK_DIR" "$OUT_DIR"

if [ ! -d "$ANIFLIVE_DIR" ]; then
  git clone --depth 1 https://github.com/Hiruynk/AnifLive-TTS.git "$ANIFLIVE_DIR"
fi

if [ "$VOICE" = "qiqi" ]; then
  GPT_PATH="${MOONLIGHT_DIR}/GPT_weights_v2/qiqi_web-e50.ckpt"
  SOVITS_PATH="${MOONLIGHT_DIR}/SoVITS_weights_v2/qiqi_web_e25_s175.pth"
  HF_GPT="https://huggingface.co/starlightmii/gptsovits-retrain-artifacts/resolve/main/webui-trained/20260909-0503/qiqi_web-e50.ckpt"
  HF_SOVITS="https://huggingface.co/starlightmii/gptsovits-retrain-artifacts/resolve/main/webui-trained/20260909-0503/qiqi_web_e25_s175.pth"
elif [ "$VOICE" = "hutao" ]; then
  GPT_PATH="${MOONLIGHT_DIR}/GPT_weights_v2/hu_tao_web-e50.ckpt"
  SOVITS_PATH="${MOONLIGHT_DIR}/SoVITS_weights_v2/hu_tao_web_e25_s475.pth"
  HF_GPT="https://huggingface.co/starlightmii/gptsovits-retrain-artifacts/resolve/main/webui-trained/20260909-0706/hu_tao_web-e50.ckpt"
  HF_SOVITS="https://huggingface.co/starlightmii/gptsovits-retrain-artifacts/resolve/main/webui-trained/20260909-0706/hu_tao_web_e25_s475.pth"
else
  echo "Usage: $0 [qiqi|hutao]" >&2
  exit 1
fi

if [ ! -f "$GPT_PATH" ]; then
  echo ">>> Downloading GPT checkpoint from starlightmii HF..."
  mkdir -p "$(dirname "$GPT_PATH")"
  curl -fL "$HF_GPT" -o "$GPT_PATH"
fi
if [ ! -f "$SOVITS_PATH" ]; then
  echo ">>> Downloading SoVITS checkpoint from starlightmii HF..."
  mkdir -p "$(dirname "$SOVITS_PATH")"
  curl -fL "$HF_SOVITS" -o "$SOVITS_PATH"
fi

PYTHON_BIN="${PYTHON_BIN:-/opt/starlight-venvs/gsv-tts-lite-env/bin/python}"
cd "${ANIFLIVE_DIR}/minimal_inference"

echo ">>> [1/3] Exporting FP32 ONNX (9 stages) for ${VOICE} (v2ProPlus)..."
"$PYTHON_BIN" export_onnx.py \
  --gpt_path "$GPT_PATH" \
  --sovits_path "$SOVITS_PATH" \
  --output_dir "${OUT_DIR}/onnx_fp32" \
  --validate

echo ">>> [2/3] Converting to Mixed-Precision FP16 (keeps sensitive SoVITS ops FP32)..."
"$PYTHON_BIN" onnx_to_fp16.py \
  --input_dir "${OUT_DIR}/onnx_fp32" \
  --output_dir "${OUT_DIR}/onnx_fp16"

echo ">>> [3/3] Compiling TensorRT CUDA .engine files (6 GB VRAM small profile)..."
"$PYTHON_BIN" onnx2trt.py \
  --input_dir "${OUT_DIR}/onnx_fp16" \
  --output_dir "${OUT_DIR}/trt_engines" \
  --shape_profile small

echo ">>> DONE! TensorRT CUDA engines ready in: ${OUT_DIR}/trt_engines"
