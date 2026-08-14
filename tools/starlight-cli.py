#!/usr/bin/env python3
"""Starlight CLI — Unified command-line interface for the Starlight Engine.

Usage:
    starlight status          # VRAM, active persona, toggle state
    starlight switch tts rvc  # Instantly swap TTS provider
    starlight bypass asr      # Text-to-LLM bypass (no ASR needed)
    starlight toggle semantic_vad off  # Flip a switch
    starlight watchdog status  # Watchdog health

Sub-commands vary by domain. All changes are persisted to master.yaml
and broadcast via the Event Bus for hot-reload.
"""

import asyncio
import sys
import os
import json
from typing import Optional

# Ensure the project root is on the path so we can import starlight packages
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + "/../..")

from core.event_bus import get_bus, metrics as bus_metrics
from core.toggles import get_all_toggles, set_toggle, on_toggle
from core.watchdog import start_watchdog, stop_watchdog, _failure_counts

console_width = 80


def print_header(title: str) -> None:
    """Print a styled header."""
    border = "=" * console_width
    print(f"\n{border}")
    print(f"  {title.center(console_width - 2)}")
    print(f"{border}\n")


def print_status_line(label: str, value: str, width: int = 30) -> None:
    """Print a labeled status line, truncating if needed."""
    label = label.ljust(20)
    value = (value[: width - 25] + "…") if len(value) > width - 25 else value.ljust(width - 25)
    print(f"  {label} {value}")


async def cmd_status() -> None:
    """Show current engine state: VRAM, toggles, watchdog health."""
    print_header("STARLIGHT ENGINE STATUS")

    # VRAM via nvidia-smi
    try:
        import subprocess
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.free", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0:
            parts = result.stdout.strip().split(", ")
            if len(parts) == 2:
                used, free = parts
                print_status_line("GPU VRAM used", f"{used} MiB")
                print_status_line("GPU VRAM free", f"{free} MiB")
    except Exception as e:
        print_status_line("GPU VRAM", f"error: {e}")

    # Active toggles
    print_status_line("Active toggles", json.dumps(get_all_toggles(), indent=2)[:60])

    # Watchdog health
    failed = [k for k, v in _failure_counts.items() if v >= 1]
    if failed:
        print_status_line("Watchdog", f"ISSUES: {', '.join(failed)}")
    else:
        print_status_line("Watchdog", "all ok")

    # Event bus metrics
    try:
        mb = bus_metrics()
        print_status_line("Events published", str(mb.get("events_published", 0)))
        print_status_line("Events delivered", str(mb.get("events_delivered", 0)))
    except Exception:
        pass

    print()


async def cmd_switch(args: list) -> None:
    """Switch a provider (TTL, LLM, ASR). Usage: starlight switch tts rvc"""
    if len(args) < 3:
        print("Usage: starlight switch <domain> <provider>")
        print("  Domains: tts, llm, asr")
        print("  Providers depend on master.yaml toggles")
        return

    domain = args[1].lower()
    provider = args[2].lower()

    # Toggle the provider in master.yaml + broadcast
    from core.toggles import set_toggle
    set_toggle(f"{domain}.provider", provider, source="cli")

    print(f"[starlight] Switched {domain}.provider -> {provider}")
    print("  (Hot-reload via Event Bus — no engine restart needed)")


async def cmd_bypass(args: list) -> None:
    """Text-to-LLM bypass (skip ASR). Usage: starlight bypass asr 'Hello'"""
    if len(args) < 3:
        print("Usage: starlight bypass asr '<text>'")
        print("  Sends text directly to the LLM, bypassing ASR transcription.")
        return

    text = " ".join(args[2:])
    print(f"[starlight] Bypassing ASR — sending directly to LLM:")
    print(f"  Text: {text[:60]}{'…' if len(text) > 60 else ''}")

    # Fire an LLM response event with the user text as the "prompt"
    # In a full integration, this would feed into the context builder.
    from core.event_bus import llm_response
    asyncio.get_event_loop().create_task(
        llm_response(content=f"[BYPASS] {text}", role="user", src="cli_bypass")
    )
    print("  [sent to LLM via Event Bus]")


async def cmd_toggle(args: list) -> None:
    """Flip a toggle switch. Usage: starlight toggle semantic_vad off"""
    if len(args) < 3:
        print("Usage: starlight toggle <key> <on|off>")
        print("  Keys from master.yaml: semantic_vad, barge_in, gpu_juggler, auto_ack_backchannel")
        return

    key = args[1].lower()
    value = args[2].lower()

    valid_keys = {"semantic_vad", "barge_in", "gpu_juggler", "auto_ack_backchannel"}
    valid_values = {"on", "off", "true", "false"}

    if key not in valid_keys:
        print(f"Invalid toggle key. Valid: {', '.join(valid_keys)}")
        return
    if value not in valid_values:
        print(f"Invalid value. Valid: {', '.join(valid_values)}")
        return

    set_toggle(key, value if value in ("on", "true") else False, source="cli")
    print(f"[starlight] Toggled {key} = {value}")


async def cmd_watchdog_status() -> None:
    """Show watchdog health."""
    failed = [k for k, v in _failure_counts.items() if v >= 1]
    if failed:
        print(f"Watchdog failures: {', '.join(failed)}")
        for k in failed:
            print(f"  {k}: {_failure_counts[k]} consecutive failures")
    else:
        print("Watchdog: all services healthy")


def main() -> None:
    """CLI entry point."""
    if len(sys.argv) < 2:
        print("Starlight Engine CLI")
        print("=" * console_width)
        print("Usage:")
        print("  starlight status          # Engine state")
        print("  starlight switch tts rvc  # Swap TTS provider")
        print("  starlight bypass asr 'text'  # Text-to-LLM bypass")
        print("  starlight toggle semantic_vad off  # Flip a switch")
        print("  starlight watchdog status  # Watchdog health")
        sys.exit(1)

    command = sys.argv[1].lower()
    args = sys.argv[2:]

    # Ensure Event Loop exists for async commands
    try:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        commands = {
            "status": cmd_status(),
            "switch": cmd_switch(args),
            "bypass": cmd_bypass(args),
            "toggle": cmd_toggle(args),
            "watchdog": cmd_watchdog_status(),
        }

        if command in commands:
            loop.run_until_complete(commands[command])
        else:
            print(f"Unknown command: {command}")
            print("Use 'starlight' with no args for help.")

        loop.close()
    except Exception as e:
        print(f"Error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()