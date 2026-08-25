#!/usr/bin/env bash
# Starlight ASR (GPU FP16) wrapper — avoids systemd path-with-space issue
exec "/opt/starlight-venvs/moonlight-v2/bin/python3" -u /home/starlight/Projects/starlight/engines/asr/starlight_asr_gpu.py "$@"
