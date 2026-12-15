"""Provider settings CLI backed by the running engine's single registry."""
from __future__ import annotations

import argparse
import getpass
import ipaddress
import json
import sys
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit

from cli.runtime import CLIError, request_json

_STATUS_FIELDS = (
    "mode", "provider", "model", "configured_model", "base_url", "key_configured",
    "state", "valid", "native_tools", "context", "workspace", "execution_access",
    "approval_required", "error", "message", "backend", "source", "last_test",
)
_TEST_FIELDS = ("checked_at", "ok", "reachable", "native_tools", "elapsed_ms", "error", "message")
_OBSERVED_FIELDS = ("provider", "base_url", "model", "ok", "checked_at", "elapsed_ms", "error")


def _public_telemetry(value):
    """Retain only a complete runtime stamp; never invent freshness locally."""
    if not isinstance(value, dict):
        return None
    identity, generated, sequence = (value.get(key) for key in ("instance_id", "generated_at", "sequence"))
    if (not isinstance(identity, str) or not 0 < len(identity) <= 128
            or not identity.isascii()
            or not all(char.isalnum() or char in "-_.:" for char in identity)
            or type(sequence) is not int or sequence < 0
            or not isinstance(generated, str) or not 0 < len(generated) <= 64
            or not generated.isascii() or any(ord(char) < 32 or ord(char) == 127 for char in generated)):
        return None
    try:
        if datetime.fromisoformat(generated).utcoffset() is None:
            return None
    except ValueError:
        return None
    return {"instance_id": identity, "generated_at": generated, "sequence": sequence}


def _canonical_base_url(value):
    """Match the provider registry's base-URL normalization without importing it."""
    try:
        if not isinstance(value, str):
            raise ValueError
        parsed = urlsplit(value.strip())
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError
        try:
            loopback = ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError:
            loopback = parsed.hostname.casefold() == "localhost"
        if parsed.scheme == "http" and not loopback:
            raise ValueError
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise ValueError
        path = parsed.path.rstrip("/")
        for suffix in ("/chat/completions", "/models"):
            if path.endswith(suffix):
                path = path[:-len(suffix)].rstrip("/")
                break
        return urlunsplit((parsed.scheme, parsed.netloc, path or "/v1", "", ""))
    except ValueError:
        raise CLIError("Cannot confirm the provider endpoint. Use a valid HTTPS base URL "
                       "or a loopback HTTP base URL before changing settings.", 2) from None


def _save_expectations(update, previous):
    """Record public requested values before the single mutation, never the key."""
    which = update["provider"]
    expected = {"provider": which, "changed": [], "config": {}}
    url_field = "local_url" if which == "local" else "router_url"
    if "base_url" in update:
        expected["config"][url_field] = _canonical_base_url(update["base_url"])
        expected["changed"].append(which + ".base_url")
    if "model" in update:
        model = update["model"].strip()
        if not model or len(model) > 200 or any(ord(char) < 32 for char in model):
            raise CLIError("Use a nonempty model ID of at most 200 characters without control characters.", 2)
        expected["config"][which + "_model"] = model
        expected["changed"].append(which + ".model")
    if update.get("api_key") or update.get("clear_key") is True:
        expected["changed"].append(which + ".key")
        expected["key_configured"] = bool(update.get("api_key"))
        previous_config = (previous or {}).get("config") or {}
        endpoint = expected["config"].get(url_field)
        if endpoint is None:
            endpoint = _canonical_base_url(previous_config.get(url_field))
        expected["config"][url_field] = endpoint
        expected["key_endpoint"] = endpoint
    if "mode" in update:
        expected["mode"] = "omni" if update["mode"] == "cloud" else update["mode"]
        expected["changed"].append("mode")
    return expected


def _confirmed_save(ack, expected):
    """An HTTP response confirms a save only when its public receipt matches."""
    message = ("The runtime did not confirm the requested provider configuration. "
               "The change may have taken effect; it was not retried. "
               "Inspect `starlight provider status` before another change.")
    if (ack.get("ok") is not True or ack.get("error") or ack.get("errors")
            or ack.get("status") not in (None, "ok")
            or ("persisted" in ack and ack["persisted"] is not True)):
        raise CLIError(message)
    changed = ack.get("changed")
    if (not isinstance(changed, list) or not all(isinstance(item, str) for item in changed)
            or len(changed) != len(set(changed)) or set(changed) != set(expected["changed"])):
        raise CLIError(message)
    try:
        settings = public_settings(ack.get("settings"))
    except CLIError:
        raise CLIError(message) from None
    if "mode" in expected and settings.get("mode") != expected["mode"]:
        raise CLIError(message)
    for key, value in expected["config"].items():
        if settings["config"].get(key) != value:
            raise CLIError(message)
    if "key_configured" in expected:
        provider = settings["providers"][expected["provider"]]
        if (provider.get("key_configured") is not expected["key_configured"]
                or provider.get("base_url") != expected["key_endpoint"]):
            raise CLIError(message)
    return settings


def public_settings(data):
    """Use the documented public fields; credential material never goes to stdout."""
    if not isinstance(data, dict) or not isinstance(data.get("providers"), dict):
        raise CLIError("The runtime did not return a provider settings snapshot")

    def provider(value):
        if not isinstance(value, dict):
            return {}
        out = {key: value[key] for key in _STATUS_FIELDS if key in value and key != "last_test"}
        test = value.get("last_test")
        out["last_test"] = ({key: test[key] for key in _TEST_FIELDS if key in test}
                            if isinstance(test, dict) else None)
        return out

    config = data.get("config") if isinstance(data.get("config"), dict) else {}
    observed = data.get("last_request")
    tasks = data.get("running_tasks")
    observation = {key: observed[key] for key in _OBSERVED_FIELDS if key in observed} if isinstance(observed, dict) else None
    if observation is not None:
        for key in ("requested_model", "reported_model"):
            value = observed.get(key)
            if value is None and key in observed:
                observation[key] = None
            elif isinstance(value, str) and 0 < len(value) <= 300 and all(ord(char) >= 32 and ord(char) != 127 for char in value):
                observation[key] = value
    return {
        "telemetry": _public_telemetry(data.get("telemetry")),
        "mode": data.get("mode"),
        "config": {key: config[key] for key in ("local_url", "router_url", "local_model", "cloud_model") if key in config},
        "active": provider(data.get("active")),
        "providers": {name: provider(data["providers"].get(name)) for name in ("local", "cloud")},
        "last_request": observation,
        "running_tasks": [{key: row[key] for key in ("id", "provider", "model", "display_model", "status") if key in row}
                          for row in tasks if isinstance(row, dict)] if isinstance(tasks, list) else [],
    }


def snapshot():
    return public_settings(request_json("/providers", timeout=5))


def status_exit(data):
    active = data.get("active") or {}
    if active.get("valid") is False or active.get("state") in (
            "error", "invalid", "unavailable", "unreachable", "not_configured", "missing_key"):
        return 1
    selected = active.get("provider")
    if selected not in ("local", "cloud"):
        selected = "local" if data.get("mode") == "local" else "cloud"
    provider = (data.get("providers") or {}).get(selected) or {}
    test = provider.get("last_test")
    if isinstance(test, dict) and test.get("ok") is False:
        return 1
    return 0


def _detail(value):
    if isinstance(value, dict):
        return str(value.get("message") or value.get("code") or "Request failed")[:400]
    return str(value)[:400]


def status_lines(data):
    active = data.get("active") or {}
    mode = {"omni": "cloud", "both": "Cloud → local fallback"}.get(data.get("mode"), data.get("mode") or "unknown")
    lines = [f"Selected mode: {mode}",
             f"Configured provider: {active.get('provider') or 'unknown'} | model: {active.get('model') or 'unknown'}"]
    stamp = data.get("telemetry")
    if stamp is not None:
        lines.append(f"Runtime snapshot: {stamp['instance_id']} | generated {stamp['generated_at']} | sequence {stamp['sequence']}")
    else:
        lines.append("Runtime snapshot freshness: unavailable")
    if active.get("state"):
        lines.append(f"Runtime state: {active['state']}")
    if active.get("workspace") or active.get("execution_access"):
        lines.append(f"Execution: {active.get('workspace', 'unknown')} | access: {active.get('execution_access', 'unknown')}")
    tasks = data.get("running_tasks") or []
    if tasks:
        for task in tasks:
            lines.append(f"Running task {task.get('id') or '?'}: {task.get('provider') or 'unknown'} | "
                         f"{task.get('display_model') or task.get('model') or 'unknown model'} | {task.get('status') or 'running'}")
    else:
        lines.append("Running provider tasks: none")
    observed = data.get("last_request")
    if isinstance(observed, dict):
        outcome = "succeeded" if observed.get("ok") is True else "failed" if observed.get("ok") is False else "not confirmed"
        when = f" at {observed['checked_at']}" if observed.get("checked_at") else ""
        requested_model = observed.get("requested_model") or observed.get("model")
        lines.append(f"Last observed request: {observed.get('provider') or 'unknown'} | {requested_model or 'unknown model'} | {outcome}{when}")
        if observed.get("reported_model") and observed["reported_model"] != requested_model:
            lines.append("  Reported model: " + observed["reported_model"])
        if observed.get("error"):
            lines.append("  " + _detail(observed["error"]))
    else:
        lines.append("Last observed request: none in this runtime")
    for name in ("local", "cloud"):
        item = data["providers"].get(name) or {}
        lines.append(f"{name.capitalize()}: {item.get('model') or '(not configured)'} | {item.get('base_url') or '(no endpoint)'}")
        key = "present" if item.get("key_configured") else "not stored"
        lines.append(f"  Credential: {key} | configuration state: {item.get('state') or 'unknown'}")
        test = item.get("last_test")
        if isinstance(test, dict):
            result = "passed" if test.get("ok") else "failed"
            when = f" at {test['checked_at']}" if test.get("checked_at") else ""
            lines.append(f"  Last provider test: {result}{when}")
            detail = test.get("error") or test.get("message")
            if detail:
                lines.append("  " + _detail(detail))
        else:
            lines.append(f"  Last provider test: not run for this configuration; use `starlight provider test {name}`")
    return lines


def show_status(data, *, json_output=False):
    if json_output:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        print("\n".join(status_lines(data)))


def _ask(label, default):
    print(f"{label} [{default}]: ", end="", file=sys.stderr, flush=True)
    return input().strip() or default


def test_configured(provider=None):
    """Legacy diagnostic alias: one test of the current selection or named provider."""
    if provider is not None and provider not in ("local", "cloud"):
        print("Usage: starlight test llm [local|cloud]", file=sys.stderr)
        return 2
    try:
        if provider is None:
            mode = snapshot().get("mode")
            if mode not in ("local", "omni", "cloud", "both"):
                raise CLIError("The runtime returned an unknown provider selection; use `starlight provider status`.")
            provider = "local" if mode == "local" else "cloud"
        return main(["test", provider])
    except CLIError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code
    except KeyboardInterrupt:
        print("Interrupted. No request was retried.", file=sys.stderr)
        return 130


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if any(word.split("=", 1)[0] in ("--api-key", "--key", "--token", "--password") for word in argv):
        print("Credentials are entered with a secure prompt, never as command-line arguments. "
              "Use `starlight provider key <local|cloud>`.", file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(prog="starlight provider",
                                     description="Configure and check the provider used by voice, HUD and terminal commands.")
    subs = parser.add_subparsers(dest="action", required=True)
    status = subs.add_parser("status", help="show saved configuration, active model and the last explicit test")
    status.add_argument("--json", action="store_true")
    configure = subs.add_parser("configure", help="configure and select a provider; an empty key keeps the saved key")
    configure.add_argument("provider", choices=("local", "cloud"))
    configure.add_argument("--base-url")
    configure.add_argument("--model")
    configure.add_argument("--keep-mode", action="store_true", help="configure without changing the selected provider")
    configure.add_argument("--json", action="store_true")
    use = subs.add_parser("use", help="select an existing provider configuration")
    use.add_argument("mode", choices=("local", "cloud", "omni", "both"))
    use.add_argument("--json", action="store_true")
    key = subs.add_parser("key", help="enter a private key securely, or explicitly clear it")
    key.add_argument("provider", choices=("local", "cloud"))
    key.add_argument("--clear", action="store_true")
    key.add_argument("--json", action="store_true")
    test = subs.add_parser("test", help="send one bounded native-tool test to the named provider")
    test.add_argument("provider", choices=("local", "cloud"))
    test.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.action == "status":
            settings = snapshot()
            show_status(settings, json_output=args.json)
            return status_exit(settings)
        if args.action == "test":
            ack = request_json("/providers/test", payload={"provider": args.provider}, timeout=30, control=True)
            settings = public_settings(ack.get("settings"))
            result = ack.get("test") if isinstance(ack.get("test"), dict) else {}
            if args.json:
                print(json.dumps({"ok": ack.get("ok") is True,
                                  "test": {k: result[k] for k in _TEST_FIELDS if k in result},
                                  "settings": settings}, ensure_ascii=False, indent=2))
            else:
                state = "passed" if ack.get("ok") is True else "failed"
                print(f"{args.provider.capitalize()} provider test: {state}")
                detail = result.get("error") or result.get("message")
                if detail:
                    print(_detail(detail))
            return 0 if ack.get("ok") is True and result.get("ok") is True else 1

        previous = None
        if args.action == "use":
            update = {"provider": "local" if args.mode == "local" else "cloud", "mode": args.mode}
        else:
            settings = snapshot()
            previous = settings
            current = settings["providers"][args.provider]
            update = {"provider": args.provider}
            if args.action == "configure":
                if args.base_url is not None:
                    update["base_url"] = args.base_url
                if args.model is not None:
                    update["model"] = args.model
                if sys.stdin.isatty():
                    if args.base_url is None:
                        update["base_url"] = _ask("API base URL", current.get("base_url") or "")
                    if args.model is None:
                        update["model"] = _ask("Exact model ID", current.get("model") or "")
                    print("Credential endpoint: " + (update.get("base_url") or current.get("base_url") or ""), file=sys.stderr)
                    secret = getpass.getpass("API key (blank keeps the saved key): ").strip()
                    if secret:
                        update["api_key"] = secret
                elif args.base_url is None and args.model is None:
                    raise CLIError("Use an interactive terminal, or supply --base-url and/or --model. "
                                   "The existing credential is preserved.", 2)
                if not args.keep_mode:
                    update["mode"] = "local" if args.provider == "local" else "omni"
            elif args.clear:
                update["clear_key"] = True
            else:
                if not sys.stdin.isatty():
                    raise CLIError("Use an interactive terminal to enter a private key, or --clear to remove it", 2)
                print("Credential endpoint: " + (current.get("base_url") or ""), file=sys.stderr)
                secret = getpass.getpass("API key (blank keeps the saved key): ").strip()
                if not secret:
                    if args.json:
                        print(json.dumps({"ok": True, "changed": [], "settings": settings}, indent=2))
                    else:
                        print("Credential unchanged.")
                    return 0
                update["api_key"] = secret
        expected = _save_expectations(update, previous)
        ack = request_json("/providers/config", payload=update, timeout=10, control=True)
        settings = _confirmed_save(ack, expected)
        if args.json:
            print(json.dumps({"ok": True, "changed": ack.get("changed", []), "settings": settings}, indent=2))
        else:
            print("Provider settings saved.")
            show_status(settings)
        return 0
    except CLIError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code
    except (EOFError, KeyboardInterrupt):
        print("Interrupted. No request was retried.", file=sys.stderr)
        return 130
