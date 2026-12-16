#!/usr/bin/env bash
# moonlight-guardian — keep the GSV-Lite TTS engine on :9880 alive.
# 2026-10-19: GPT-SoVITS was purged; GSV-Lite is the only engine. This guardian
# no longer reads the engine selector for unit names and no longer recreates the
# legacy moonlight-tts unit (that recreation is what kept resurrecting GPT-SoVITS
# on 2026-10-18/19). If the purged legacy unit is somehow active, it is stopped.
# Health rule: unit ACTIVE + port LISTENING. Do NOT require a /health HTTP
# response — the engine is single-threaded, so during model load / synthesis it
# cannot answer within the timeout, which would cause a false-positive kill loop.
set -uo pipefail

PORT=9880
LOG="$HOME/.hermes/moonlight-tts/guardian.log"
UNIT="gsv-lite-tts.service"
UNIT_FILE="$HOME/.config/systemd/user/gsv-lite-tts.service"
REPO_UNIT="/home/starlight/Projects/starlight-engine/runtime/gsv-lite-tts.service"
LEGACY="moonlight-tts.service"

# Anti-resurrection: if the purged legacy engine is somehow running, stop it.
if systemctl --user is-active --quiet "$LEGACY" 2>/dev/null; then
  echo "$(date '+%F %T') legacy $LEGACY active — stopping it" >> "$LOG"
  systemctl --user stop "$LEGACY"
fi

# Healthy = active unit + port open (process alive, possibly busy synthesizing).
if systemctl --user is-active --quiet "$UNIT" && ss -ltn | grep -qE ":${PORT} " ; then
  exit 0
fi

# Self-heal the unit symlink if it went missing, then bring the engine up.
if [ ! -e "$UNIT_FILE" ] && [ -f "$REPO_UNIT" ]; then
  echo "$(date '+%F %T') unit file missing — linking from repo" >> "$LOG"
  systemctl --user link "$REPO_UNIT"
  systemctl --user daemon-reload
fi
if systemctl --user is-active --quiet "$UNIT"; then
  systemctl --user restart "$UNIT"
  echo "$(date '+%F %T') port ${PORT} not listening — restarted $UNIT" >> "$LOG"
else
  if systemctl --user enable --now "$UNIT" 2>>"$LOG"; then
    echo "$(date '+%F %T') engine down — started $UNIT" >> "$LOG"
  else
    echo "$(date '+%F %T') could not start $UNIT (unit file missing?)" >> "$LOG"
  fi
fi
