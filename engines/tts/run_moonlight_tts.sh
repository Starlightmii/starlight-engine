#!/bin/bash
# Moonlight TTS launcher.
#
# VRAM coordination (2026-08-16): loading a GPT-SoVITS voice has a transient
# peak of ~2.2GB. With MiniCPM5 (starlight-llm, ~780MB) + ASR (~1.6GB) resident
# on a 6GB card, only ~800MB is free — not enough for the load peak, so a TTS
# restart while the LLM is up OOMs on preload ("CUDA out of memory").
#
# Fix: pause starlight-llm for the voice-load window, wait until both voices
# are resident, then resume it. At steady state all three coexist (~5.3GB).
# A trap guarantees the LLM is resumed even if the server crashes on startup.

LLM_UNIT="starlight-llm"
SERVER="/home/starlight/.hermes/moonlight-tts/moonlight_server.py"
PY="/run/media/starlight/Data Storage/MOONLIGHT V2/.venv/bin/python"
HEALTH_URL="http://127.0.0.1:9880/health"
LLM_MODE_FILE="$HOME/.hermes/moonlight-voice/llm_mode"

# Cloud-primary guard (2026-08-16): when LLM mode is "omni" the cloud Fastest
# model is primary and the local LLM is an ON-DEMAND offline fallback only.
# It must NOT be kept resident — it squeezes VRAM and evicts a TTS voice.
# So we only pause/resume the local LLM when it's actually the primary brain.
llm_is_primary=1
if [ "$(cat "$LLM_MODE_FILE" 2>/dev/null)" = "omni" ]; then
    llm_is_primary=0
fi

llm_was_active=0
if [ "$llm_is_primary" = "1" ] && systemctl --user is-active --quiet "$LLM_UNIT" 2>/dev/null; then
    llm_was_active=1
fi

resume_llm() {
    if [ "$llm_was_active" = "1" ]; then
        systemctl --user start "$LLM_UNIT" 2>/dev/null || true
        echo "[run_moonlight_tts] Resumed $LLM_UNIT after voice-load window"
    fi
}
# Always resume the LLM on exit (normal stop or crash).
trap resume_llm EXIT

# 1. Free VRAM for the voice-load peak.
if [ "$llm_was_active" = "1" ]; then
    echo "[run_moonlight_tts] Pausing $LLM_UNIT to free VRAM for voice load"
    systemctl --user stop "$LLM_UNIT" 2>/dev/null || true
    sleep 3
elif [ "$llm_is_primary" = "0" ]; then
    # Cloud-primary: make sure the local LLM is NOT resident during/after load.
    if systemctl --user is-active --quiet "$LLM_UNIT" 2>/dev/null; then
        echo "[run_moonlight_tts] mode=omni — stopping resident $LLM_UNIT (on-demand fallback only)"
        systemctl --user stop "$LLM_UNIT" 2>/dev/null || true
        sleep 3
    fi
fi

# 2. Start the TTS server (it does its own startup preload of qiqi).
"$PY" -u "$SERVER" &
SERVER_PID=$!

# 3. Wait for both voices to become resident (up to ~120s), then resume LLM.
for i in $(seq 1 60); do
    sleep 2
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then
        echo "[run_moonlight_tts] Server exited early"
        break
    fi
    loaded=$(curl -sf "$HEALTH_URL" --max-time 3 2>/dev/null \
        | python3 -c 'import sys,json;print(len(json.load(sys.stdin).get("voices_loaded",[])))' 2>/dev/null)
    if [ "${loaded:-0}" -ge 2 ]; then
        echo "[run_moonlight_tts] Both voices resident after ~$((i*2))s"
        break
    fi
done

# Resume the LLM now that the load peak has passed (trap also covers crashes).
resume_llm
trap - EXIT

# 4. Keep the script alive with the server (systemd tracks this PID).
wait "$SERVER_PID"
