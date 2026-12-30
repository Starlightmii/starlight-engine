#!/usr/bin/env bash
# moonlight-guardian — keep the native starlight-ggml-tts.service (v9.0 CUDA) on :9880 alive.
# Stops any retired legacy units (moonlight-tts.service, gsv-lite-tts.service) if resurrected.
set -uo pipefail

PORT=9880
LOG="$HOME/.hermes/moonlight-tts/guardian.log"
UNIT="starlight-ggml-tts.service"

mkdir -p "$(dirname "$LOG")"

# Anti-resurrection: stop retired legacy TTS engines if active.
for LEGACY in moonlight-tts.service gsv-lite-tts.service; do
  if systemctl --user is-active --quiet "$LEGACY" 2>/dev/null; then
    echo "$(date '+%F %T') retired $LEGACY active — stopping it" >> "$LOG"
    systemctl --user stop "$LEGACY"
  fi
done

# Healthy = active unit + /health returns 200 (v9.0 is multi-threaded, answers in <1ms during synth).
if systemctl --user is-active --quiet "$UNIT" && curl -sf --max-time 2 "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
  exit 0
fi

if systemctl --user is-active --quiet "$UNIT"; then
  systemctl --user restart "$UNIT"
  echo "$(date '+%F %T') :${PORT} /health failed — restarted $UNIT" >> "$LOG"
else
  if systemctl --user enable --now "$UNIT" 2>>"$LOG"; then
    echo "$(date '+%F %T') engine down — started $UNIT" >> "$LOG"
  else
    echo "$(date '+%F %T') could not start $UNIT" >> "$LOG"
  fi
fi
