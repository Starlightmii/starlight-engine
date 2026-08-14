#!/usr/bin/env bash
# Starlight voice loop wrapper — avoids systemd path-with-space issue
exec "/run/media/starlight/Data Storage/MOONLIGHT V2/.venv/bin/python3" -u /home/starlight/Projects/starlight/engines/voice/main.py "$@"
