#!/bin/bash
# GPU VRAM manager — manages Qiqi+Mi residency on the RTX 3050 (6GB)
exec /opt/starlight-venvs/moonlight-v2/bin/python3 /home/starlight/Projects/starlight-engine/scripts/moonlight_voice/resource_manager.py --once
