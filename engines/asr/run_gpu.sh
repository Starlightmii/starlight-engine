#!/usr/bin/env bash
# Starlight ASR (GPU FP16) wrapper — avoids systemd path-with-space issue
exec "/run/media/starlight/Data Storage/MOONLIGHT V2/.venv/bin/python3" -u /home/starlight/Projects/starlight/engines/asr/starlight_asr_gpu.py "$@"
