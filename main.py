#!/usr/bin/env python3
"""Starlight's canonical CLI: explicit administration or an owner command."""
import os
import subprocess
import sys

CLI_COMMANDS = (
    "switchboard", "status", "health", "tts-say", "llm-chat", "chat", "metrics",
    "start", "stop", "restart", "restart-failed", "off", "on", "tts", "enable",
    "disable", "logs", "fix", "watch", "test", "diagnose", "voice", "mic", "ui",
    "core", "os", "cockpit", "test-gpu", "test-audio", "test-asr", "test-tts",
    "test-llm", "test-pipeline", "test-latency", "--help", "-h", "help",
)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    root = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, root)
    original_argv = sys.argv
    sys.argv = [original_argv[0], *args]
    try:
        if not args:
            from cli.switchboard import show_usage
            show_usage()
            return 0
        command = args[0]
        if command in ("up", "hud"):
            if len(args) > 1:
                help_only = args[1:] in (["--help"], ["-h"])
                print(f"Usage: starlight {command}", file=sys.stdout if help_only else sys.stderr)
                return 0 if help_only else 2
            launcher = os.path.join(root, "packages", "cli", "bin", "starlight.mjs")
            try:
                return subprocess.run(["node", launcher, command], cwd=root).returncode
            except OSError:
                print("The HUD launcher could not start. Install Node.js and check the Starlight checkout.", file=sys.stderr)
                return 1
        if command == "provider":
            from cli.provider_commands import main as provider_main
            return provider_main(args[1:])
        if command == "desktop":
            sys.path.insert(0, os.path.join(root, "engines", "voice"))
            from desktop.terminal import cli
            return cli(args[1:])
        if command == "engine":
            if args[1:] in (["--help"], ["-h"]):
                print("Usage: starlight engine\nStart the engine core HTTP service.")
                return 0
            if len(args) != 1:
                print("Usage: starlight engine", file=sys.stderr)
                return 2
            from engines.core.engine import main as engine_main
            return engine_main() or 0
        if command in ("power", "lock", "unlock", "canvas", "scan", "briefing", "look"):
            from cli.jarvis_commands import main as jarvis_main
            return jarvis_main(args)
        if command in CLI_COMMANDS or command.startswith("test-"):
            from cli.switchboard import main as cli_main
            return cli_main(args) or 0
        from cli.runtime import chat_cli
        return chat_cli(args[1:], literal=True) if command == "--" else chat_cli(args)
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
    finally:
        sys.argv = original_argv


if __name__ == "__main__":
    raise SystemExit(main())
