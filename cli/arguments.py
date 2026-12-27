"""Validate reserved switchboard commands before they can perform actions."""
import argparse

from cli.runtime import CLIError

_NO_ARGS = {"health", "metrics", "restart-failed", "on", "fix", "watch", "diagnose"}
_TEST_ARITY = {"gpu": 0, "audio": 0, "mic": 0, "pipeline": 0, "latency": 0,
               "asr": 1, "tts": 2, "llm": 1}
_PERSONAS = {"moonlight", "zero_two"}
UI_PAGES = ("dash", "chat", "workers", "miclab", "settings", "doctor", "memory", "stt")


def _require(condition, usage):
    if not condition:
        raise CLIError("Usage: starlight " + usage, 2)


def validate(cmd, args, services):
    """Prompts belong only to chat/llm-chat; reserved arguments are not ignored."""
    if cmd in _NO_ARGS:
        _require(not args, cmd)
    elif cmd == "status":
        _require(not args or args == ["--json"], "status [--json]")
    elif cmd in ("start", "stop", "restart"):
        _require(len(args) <= 1 and (not args or args[0] in services or args[0] == "all"), cmd + " [service|all]")
    elif cmd in ("enable", "disable"):
        _require(len(args) == 1 and args[0] in services, cmd + " <known-service>")
    elif cmd == "off":
        _require(not args or len(args) == 1 and args[0] in ("--all", "--partial"),
                 "off [--partial|--all]")
    elif cmd == "tts":
        _require(not args or len(args) == 1 and args[0] in ("on", "off", "status"), "tts [on|off|status]")
    elif cmd == "logs":
        _require(len(args) <= 3 and (not args or args[0] in services or args[0] == "all")
                 and all(a == "-f" or a.isdigit() and 1 <= int(a) <= 10000 for a in args[1:]),
                 "logs [service|all] [1..10000] [-f]")
    elif cmd == "tts-say":
        _require(len(args) >= 2 and not args[0].startswith("-"), "tts-say <voice> <text>")
    elif cmd == "llm-chat":
        _require(bool(args) and not args[0].startswith("-"), "llm-chat <message>")
    elif cmd == "test" or cmd.startswith("test-"):
        target = args[0] if cmd == "test" and args else cmd[5:] if cmd.startswith("test-") else ""
        rest = args[1:] if cmd == "test" else args
        _require(target in _TEST_ARITY and len(rest) <= _TEST_ARITY[target]
                 and (not rest or not rest[0].startswith("-")),
                 "test <gpu|audio|asr|tts|llm|pipeline|latency> [target arguments]")
        if target == "llm":
            _require(not rest or rest[0] in ("local", "cloud"), "test llm [local|cloud]")
    elif cmd == "mic":
        _require(not args or args in (["list"], ["level"]) or len(args) == 2 and args[0] == "use"
                 and bool(args[1]) and not args[1].startswith("-"), "mic [list|level|use <device>]")
    elif cmd in ("core", "os"):
        _require(not args or len(args) == 1 and args[0] in _PERSONAS, cmd + " [moonlight|zero_two]")
    elif cmd == "cockpit":
        rest = args[1:] if args[:1] == ["classic"] else args
        _require(not rest or len(rest) == 1 and rest[0] in _PERSONAS, "cockpit [classic] [moonlight|zero_two]")
    elif cmd == "ui":
        parser = argparse.ArgumentParser(prog="starlight ui", add_help=False)
        parser.add_argument("--skip-intro", "--no-login", action="store_true")
        parser.add_argument("--setup", action="store_true")
        parser.add_argument("--page", choices=UI_PAGES)
        args = ["--page", args[0], *args[1:]] if args and not args[0].startswith("-") else args
        parser.parse_args(args)
    elif cmd == "voice":
        if not args:
            return
        action, rest = args[0], args[1:]
        if action in ("start", "stop", "status", "menu", "help", "test-wake"):
            _require(not rest, "voice " + action)
        elif action == "mode":
            _require(not rest or len(rest) == 1 and rest[0] in ("local", "cloud", "omni", "both"),
                     "voice mode [local|cloud|both]")
        elif action in ("gpu", "tts", "asr"):
            _require(not rest or len(rest) == 1 and rest[0] in ("on", "off", "status"), "voice " + action + " [on|off|status]")
        elif action == "wake":
            _require(len(rest) == 1 and rest[0] in ("on", "off"), "voice wake <on|off>")
        elif action == "voices":
            _require(not rest or rest == ["status"] or len(rest) == 2
                     and rest[0] in ("qiqi", "hu_tao", "zero_two", "both") and rest[1] in ("on", "off"),
                     "voice voices [status|<qiqi|hu_tao|zero_two|both> <on|off>]")
        elif action == "ui":
            validate("ui", rest, services)
        else:
            raise CLIError("Unknown voice command. Use `starlight voice help`.", 2)
