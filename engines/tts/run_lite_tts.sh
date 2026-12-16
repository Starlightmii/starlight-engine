#!/usr/bin/env bash
# Launch the GSV-TTS-Lite engine from the terminal with environment variables.
#
# Deliberately NOT a systemd unit: the operator runs this from a terminal so the
# live log is visible and the process is easy to kill. No `systemctl` anywhere.
#
#   ./run_lite_tts.sh              # foreground (Ctrl-C to stop)
#   ./run_lite_tts.sh --bg         # background, logs to $LOG
#   ./run_lite_tts.sh --stop       # stop whatever holds the port
#   ./run_lite_tts.sh --status     # health + pid + port
#
# Every knob below is an environment variable — see ENV overrides at the bottom.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${LITE_TTS_PYTHON:-/opt/starlight-venvs/gsv-tts-lite-env/bin/python}"
LOG="${LITE_TTS_LOG:-/tmp/lite_tts.log}"

# ---------------------------------------------------------------- environment
# Bind locally only. Never 0.0.0.0 unless you have explicitly secured this.
export LITE_TTS_HOST="${LITE_TTS_HOST:-127.0.0.1}"
export LITE_TTS_PORT="${LITE_TTS_PORT:-9880}"

# fp16 + flash-attn measured ~2x faster on this GPU. flash-attn is fp16/bf16
# only, and Lite's Config.backend_for_dtype() will drop it automatically if you
# force fp32 here (LITE_TTS_HALF=0) instead of crashing.
export LITE_TTS_HALF="${LITE_TTS_HALF:-1}"

# Pretrained bases + g2p: hubert, roberta, sv, s1v3.ckpt, s2Gv2ProPlus.pth.
export GSV_MODELS_DIR="${GSV_MODELS_DIR:-/home/starlight/.cache/gsv}"

# 6 GB card shared with ASR + llama.cpp — reduce fragmentation.
export PYTORCH_CUDA_ALLOC_CONF="${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}"
export CUDA_DEVICE_ORDER="${CUDA_DEVICE_ORDER:-PCI_BUS_ID}"
export PYTHONUNBUFFERED=1
# Native PipeWire WebRTC AEC playback route; systemd unit sets this too.
export STARLIGHT_EXPERIMENTAL_NATIVE_AEC="${STARLIGHT_EXPERIMENTAL_NATIVE_AEC:-1}"

port_pid() {
  ss -ltnp 2>/dev/null | awk -v p=":${LITE_TTS_PORT}" '$4 ~ p {print $NF}' \
    | grep -oE 'pid=[0-9]+' | cut -d= -f2 | head -1
}

case "${1:-}" in
  --stop)
    pid="$(port_pid || true)"
    if [ -n "${pid:-}" ]; then
      kill -TERM "$pid" && echo "stopped pid $pid (:${LITE_TTS_PORT})"
    else
      echo "nothing listening on :${LITE_TTS_PORT}"
    fi
    exit 0 ;;
  --status)
    echo "port :${LITE_TTS_PORT} pid: $(port_pid || echo none)"
    curl -s -m 5 "http://${LITE_TTS_HOST}:${LITE_TTS_PORT}/health" || echo "(no response)"
    echo
    exit 0 ;;
  --bg)
    if [ -n "$(port_pid || true)" ]; then
      echo "already listening on :${LITE_TTS_PORT} (pid $(port_pid))" >&2
      exit 1
    fi
    : > "$LOG"
    setsid nohup "$PY" -u "$HERE/lite_server.py" >> "$LOG" 2>&1 &
    echo "started in background — pid $! — log $LOG"
    echo "tail -f $LOG"
    exit 0 ;;
  -h|--help)
    sed -n '2,14p' "$0"; exit 0 ;;
esac

# ---------------------------------------------------------------- foreground
[ -x "$PY" ] || { echo "python not found: $PY" >&2; exit 1; }
echo "[lite] host=$LITE_TTS_HOST port=$LITE_TTS_PORT half=$LITE_TTS_HALF models=$GSV_MODELS_DIR"
echo "[lite] python=$PY"
echo "[lite] Ctrl-C to stop"
exec "$PY" -u "$HERE/lite_server.py"