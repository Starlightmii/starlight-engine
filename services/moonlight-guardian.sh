#!/usr/bin/env bash
# moonlight-guardian — ensure the ACTIVE TTS engine on :9880 is alive.
# Engine-aware: reads ~/.hermes/moonlight-tts/engine ("gptsovits" | "omnivoice")
# and keeps exactly that engine running, stopping the other if it's squatting :9880.
# Health rule: the unit must be ACTIVE and the port must be LISTENING.
# NOTE: do NOT require a /health HTTP response — the engine is single-threaded,
# so during model load / synthesis it cannot answer within the timeout, which
# would cause a false-positive kill loop. Port listening = process alive.
set -uo pipefail

PORT=9880
LOG="$HOME/.hermes/moonlight-tts/guardian.log"
ENGINE_FILE="$HOME/.hermes/moonlight-tts/engine"

ENGINE="$(cat "$ENGINE_FILE" 2>/dev/null || echo gptsovits)"
case "$ENGINE" in
  omnivoice) UNIT="starlight-omnivoice-tts.service"; OTHER="moonlight-tts.service" ;;
  *)         UNIT="moonlight-tts.service";          OTHER="starlight-omnivoice-tts.service" ;;
esac

# If the OTHER engine is squatting the port, stop it so the active one can bind.
if systemctl --user is-active --quiet "$OTHER"; then
  echo "$(date '+%F %T') engine=$ENGINE — stopping other engine $OTHER" >> "$LOG"
  systemctl --user stop "$OTHER"
fi

# Healthy = active unit + port open (process alive, possibly busy synthesizing)
if systemctl --user is-active --quiet "$UNIT" && ss -ltn | grep -qE ":${PORT} " ; then
  exit 0
fi

# Engine not healthy. If the unit file is gone entirely, recreate it first (gptsovits only).
if ! systemctl --user list-unit-files "$UNIT" >/dev/null 2>&1 || \
   ! systemctl --user is-enabled "$UNIT" >/dev/null 2>&1; then
  if [ "$ENGINE" = "gptsovits" ]; then
    echo "$(date '+%F %T') unit missing — recreating" >> "$LOG"
    cat > "$HOME/.config/systemd/user/$UNIT" <<'EOF'
[Unit]
Description=Moonlight TTS engine (Qiqi + Mi, :9880)
After=network.target

[Service]
Type=simple
WorkingDirectory=/home/starlight/.hermes/moonlight-tts
ExecStart=/home/starlight/.hermes/moonlight-tts/.venv/bin/python /home/starlight/.hermes/moonlight-tts/moonlight_server.py
Restart=on-failure
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
EOF
    systemctl --user daemon-reload
    systemctl --user enable --now "$UNIT"
    echo "$(date '+%F %T') unit recreated + started" >> "$LOG"
    exit 0
  else
    echo "$(date '+%F %T') omnivoice unit missing/disabled — enabling" >> "$LOG"
    systemctl --user daemon-reload
    systemctl --user enable --now "$UNIT"
    exit 0
  fi
fi

# Unit exists but down — restart it.
systemctl --user restart "$UNIT"
echo "$(date '+%F %T') engine=$ENGINE down — restarted $UNIT" >> "$LOG"
