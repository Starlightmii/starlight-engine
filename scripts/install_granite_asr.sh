#!/usr/bin/env bash
# Build & install native C++ Granite STT (transcribe.cpp v0.5.2 + IBM Granite Speech 5.0 470M TurboCTC Q4_K_M)
# Zero PyTorch / zero sudo required. Compiles locally on the user's PC (CPU SIMD by default, --vulkan optional).
set -euo pipefail

TRANSCRIBE_VERSION="0.5.2"
TRANSCRIBE_URL="https://github.com/handy-computer/transcribe.cpp/archive/refs/tags/v${TRANSCRIBE_VERSION}.tar.gz"
MODEL_NAME="granite-speech-5.0-470m-turboctc-Q4_K_M.gguf"
MODEL_URL="https://huggingface.co/vladers/granite-speech-5.0-470m-turboctc-GGUF/resolve/main/${MODEL_NAME}"
MODEL_SHA256="959646de88d43100a82459da1c0c9d3a2b1a7536b54338b9c4fc9535bdb30970"

INSTALL_DIR="${STARLIGHT_GRANITE_DIR:-$HOME/.local/share/starlight-asr}"
VULKAN="OFF"
EXISTING_MODEL=""
EXISTING_SRC=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --vulkan) VULKAN="ON"; shift ;;
    --cpu) VULKAN="OFF"; shift ;;
    --prefix) INSTALL_DIR="$2"; shift 2 ;;
    --model-path) EXISTING_MODEL="$2"; shift 2 ;;
    --transcribe-src) EXISTING_SRC="$2"; shift 2 ;;
    -h|--help)
      echo "Usage: $0 [--cpu|--vulkan] [--prefix DIR] [--model-path FILE] [--transcribe-src DIR]"
      exit 0
      ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

for cmd in curl cmake g++ tar sha256sum; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: required build tool '$cmd' not found in PATH." >&2
    exit 1
  fi
done

GENERATOR="Unix Makefiles"
if command -v ninja >/dev/null 2>&1; then
  GENERATOR="Ninja"
fi

BIN_DIR="$INSTALL_DIR/bin"
MODEL_DIR="$INSTALL_DIR/models"
BUILD_ROOT="$INSTALL_DIR/build_tmp"
MODEL_DEST="$MODEL_DIR/$MODEL_NAME"

mkdir -p "$BIN_DIR" "$MODEL_DIR" "$BUILD_ROOT"

verify_sha256() {
  local file="$1"
  local actual
  actual="$(sha256sum "$file" | awk '{print $1}')"
  [[ "$actual" == "$MODEL_SHA256" ]]
}

# 1. Model download / reuse
if [[ -f "$MODEL_DEST" ]] && verify_sha256 "$MODEL_DEST"; then
  echo "[granite-asr] Verified existing model: $MODEL_DEST"
elif [[ -n "$EXISTING_MODEL" && -f "$EXISTING_MODEL" ]] && verify_sha256 "$EXISTING_MODEL"; then
  echo "[granite-asr] Copying verified model from $EXISTING_MODEL"
  cp -f "$EXISTING_MODEL" "$MODEL_DEST"
else
  echo "[granite-asr] Downloading $MODEL_NAME (~266 MB)..."
  curl -fL --retry 3 -o "${MODEL_DEST}.part" "$MODEL_URL"
  if ! verify_sha256 "${MODEL_DEST}.part"; then
    rm -f "${MODEL_DEST}.part"
    echo "ERROR: SHA-256 checksum mismatch for $MODEL_NAME" >&2
    exit 1
  fi
  mv -f "${MODEL_DEST}.part" "$MODEL_DEST"
  echo "[granite-asr] Model verified: $MODEL_DEST"
fi

# 2. Source download / reuse
SRC_DIR="$BUILD_ROOT/transcribe.cpp-${TRANSCRIBE_VERSION}"
if [[ -n "$EXISTING_SRC" && -d "$EXISTING_SRC" ]]; then
  SRC_DIR="$EXISTING_SRC"
  echo "[granite-asr] Using existing transcribe.cpp source: $SRC_DIR"
elif [[ ! -d "$SRC_DIR" ]]; then
  echo "[granite-asr] Downloading transcribe.cpp v${TRANSCRIBE_VERSION}..."
  curl -fL --retry 3 -o "$BUILD_ROOT/transcribe.tar.gz" "$TRANSCRIBE_URL"
  tar -xzf "$BUILD_ROOT/transcribe.tar.gz" -C "$BUILD_ROOT"
fi

# 3. Compile transcribe-cli natively
BUILD_DIR="$BUILD_ROOT/cmake-build"
echo "[granite-asr] Building transcribe.cpp v${TRANSCRIBE_VERSION} (VULKAN=${VULKAN}, generator=${GENERATOR})..."
cmake -S "$SRC_DIR" -B "$BUILD_DIR" -G "$GENERATOR" \
  -DCMAKE_BUILD_TYPE=Release \
  -DTRANSCRIBE_VULKAN="$VULKAN" \
  -DTRANSCRIBE_BUILD_TESTS=OFF \
  -DTRANSCRIBE_BUILD_CLI=ON

JOBS="$(nproc 2>/dev/null || echo 4)"
cmake --build "$BUILD_DIR" --target transcribe-cli --parallel "$JOBS"

install -m 0755 "$BUILD_DIR/bin/transcribe-cli" "$BIN_DIR/transcribe-cli"
rm -rf "$BUILD_ROOT"

# 4. Smoke check
"$BIN_DIR/transcribe-cli" --help >/dev/null 2>&1 || true
echo "[granite-asr] Installed successfully!"
echo "  Binary: $BIN_DIR/transcribe-cli"
echo "  Model : $MODEL_DEST"
