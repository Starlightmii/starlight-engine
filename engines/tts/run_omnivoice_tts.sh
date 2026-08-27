#!/bin/bash
# OmniVoice TTS launcher (branch: omnivoice-engine).
# Drop-in replacement for run_moonlight_tts.sh — same port :9880, same API.
#
# VRAM coordination: OmniVoice loads ~2.1GB (+FlashInfer buffers). With ASR
# (~1.4GB) resident on the 6GB card there is room, but if the local LLM is
# primary we pause it for the load window, same trick as run_moonlight_tts.sh.

LLM_UNIT="starlight-llm"
SERVER="/home/starlight/Projects/starlight/engines/tts/omnivoice_server.py"
PY="/opt/starlight-venvs/omnivoice-env/bin/python"
HEALTH_URL="http://127.0.0.1:9880/health"
LLM_MODE_FILE="$HOME/.hermes/moonlight-voice/llm_mode"

export PYTHONUNBUFFERED=1
unset PYTHONPATH

llm_is_primary=1
if [ "$(cat "$LLM_MODE_FILE" 2>/dev/null)" = "omni" ]; then
    llm_is_primary=0
fi

llm_was_active=0
if [ "$llm_is_primary" = "1" ] && systemctl --user is-active --quiet "$LLM_UNIT" 2>/dev/null; then
    llm_was_active=1
    echo "[omnivoice] pausing $LLM_UNIT for model load window"
    systemctl --user stop "$LLM_UNIT" || true
fi

resume_llm() {
    if [ "$llm_was_active" = "1" ]; then
        echo "[omnivoice] resuming $LLM_UNIT"
        systemctl --user start "$LLM_UNIT" || true
    fi
}
trap resume_llm EXIT

# Wait for :9880 to be free (moonlight-tts must be stopped first)
for i in $(seq 1 15); do
    if ! curl -s -m 2 "$HEALTH_URL" >/dev/null 2>&1; then
        break
    fi
    echo "[omnivoice] :9880 busy, waiting for it to free ($i/15)"
    sleep 2
done

exec "$PY" "$SERVER"
