#!/bin/bash
# GPU VRAM manager — manages Qiqi+Mi residency on the RTX 3050 (6GB)
exec /home/starlight/.hermes/hermes-agent/venv/bin/python3 /home/starlight/Projects/starlight/scripts/moonlight_voice/resource_manager.py --once
