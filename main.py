#!/usr/bin/env python3
"""Starlight Engine — unified entry point.

Dispatch:
  starlight <cmd>   → cli/switchboard.py (status, health, voice, test, ...)
  starlight engine  → engines/core/engine.py (the :8771 REST/WS/SSE service)
  starlight         → usage

The engine core (:8771) is the live runtime; everything else is managed
through the switchboard CLI or systemd --user units (see services/).
"""
import sys
import os

CLI_COMMANDS = (
    "switchboard", "status", "health",
    "tts-say", "llm-chat", "chat", "metrics",
    "start", "stop", "restart", "restart-failed",
    "off", "on",
    "tts",
    "enable", "disable",
    "logs", "fix", "watch",
    "test", "diagnose",
    "voice", "mic", "ui", "core", "os",
    # Hyphenated test aliases (starlight test-latency == starlight test latency)
    "test-gpu", "test-audio", "test-asr", "test-tts",
    "test-llm", "test-pipeline", "test-latency",
    # NOTE: "engine" is deliberately NOT here — it must fall through to the
    # real engine boot branch below (engines/core/engine.py, :8771).
    "--help", "-h", "help",
)

if __name__ == "__main__":
    # Ensure project root is importable
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

    if len(sys.argv) > 1 and sys.argv[1] in CLI_COMMANDS:
        from cli.switchboard import main as cli_main
        cli_main()
    elif len(sys.argv) > 1 and sys.argv[1] == "engine":
        # Boot the REAL engine core (:8771)
        from engines.core.engine import main as engine_main
        engine_main()
    else:
        from cli.switchboard import show_usage
        show_usage()
