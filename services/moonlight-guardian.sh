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
  # ZOMBIE-VOICE CHECK (2026-08-31): /health answers 200 even when the
  # voices are broken (meta-tensor state) — every /say then 500s and the
  # voice loop silently falls back to Pocket forever. If the port is up but
  # voices_loaded is empty on the gptsovits engine, restart it.
  if [ "$ENGINE" != "omnivoice" ]; then
    # 2026-08-31 (evening): parse JSON properly instead of grep-with-regex.
    # The old pattern '"voices_loaded":\[[^]]*' assumed NO space after the colon,
    # but json.dumps emits ': ' — so it matched zero bytes on every healthy probe
    # and restarted a healthy engine every ~6 min for 3 hours (26 restarts).
    # Any non-empty voices_loaded list = healthy (names may change; count instead).
    VL=$(curl -s --max-time 4 "http://127.0.0.1:${PORT}/health" 2>/dev/null | python3 -c 'import sys,json; d=json.load(sys.stdin); print(len(d.get("voices_loaded",[])) or "")' 2>/dev/null || true)
    # If curl failed (engine busy synthesizing), VL=0 too — only treat as
    # zombie when the unit has been up >90s (past model-load) AND three
    # consecutive guardian ticks see zero voices. Track via a stamp file.
    STAMP="$HOME/.hermes/moonlight-tts/.guardian_zombie_streak"
    if [ "${VL:-0}" = "0" ]; then
      UP=$(systemctl --user show "$UNIT" -p ActiveEnterTimestamp --value 2>/dev/null)
      AGE=$(($(date +%s) - $(date -d "$UP" +%s 2>/dev/null || date +%s)))
      if [ "$AGE" -gt 90 ]; then
        N=$(cat "$STAMP" 2>/dev/null || echo 0); N=$((N+1)); echo "$N" > "$STAMP"
        if [ "$N" -ge 3 ]; then
          echo "0" > "$STAMP"
          echo "$(date '+%F %T') zombie voices (health 200, 0 loaded, 3 ticks) — restarting $UNIT" >> "$LOG"
          systemctl --user restart "$UNIT"
          exit 0
        fi
      fi
    else
      echo "0" > "$STAMP" 2>/dev/null
    fi
  fi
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
