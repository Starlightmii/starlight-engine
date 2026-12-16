#!/usr/bin/env bash
# Starlight ASR (Parakeet-Unified EN 0.6B, GPU FP16) — wrapper avoids systemd path-with-space issue
exec "/run/media/starlight/Data Storage/MOONLIGHT V2/.venv/bin/python3" -u /home/starlight/Projects/starlight-engine/engines/asr/parakeet_asr_server.py "$@"
