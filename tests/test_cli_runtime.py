"""Real launcher + isolated local API fixtures; no engine/model/service actions."""
from __future__ import annotations

import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import shutil
import subprocess
import sys
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def settings():
    return {
        "mode": "omni",
        "config": {"router_url": "https://cloud.example.invalid/v1", "cloud_model": "chosen-cloud-model",
                   "local_url": "http://127.0.0.1:8081/v1", "local_model": "auto"},
        "active": {"mode": "omni", "provider": "cloud", "model": "chosen-cloud-model",
                   "valid": True, "state": "untested", "workspace": "host", "execution_access": "system"},
        "providers": {
            "local": {"base_url": "http://127.0.0.1:8081/v1", "model": "auto", "key_configured": False,
                      "state": "ready", "last_test": None},
            "cloud": {"base_url": "https://cloud.example.invalid/v1", "model": "chosen-cloud-model",
                      "key_configured": True, "state": "untested", "last_test": None},
        },
    }


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    state = {"settings": settings(), "requests": [], "overrides": {}}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.handle_request()

        def do_POST(self):
            self.handle_request()

        def handle_request(self):
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"null")
            state["requests"].append({"method": self.command, "path": self.path,
                                      "body": payload, "control": self.headers.get("X-Starlight-Control")})
            key = (self.command, self.path)
            if key in state["overrides"]:
                result = state["overrides"][key]
                if callable(result):
                    result = result(self)
                if result is None:
                    return
                code, data = result
            elif key == ("GET", "/permissions"):
                code, data = 200, {"mode": "system", "control_token": "fixture-control-never-display"}
            elif key == ("GET", "/providers"):
                code, data = 200, state["settings"]
            elif key == ("POST", "/chat"):
                code, data = 200, {"status": "ok", "response": "Fixture completed.",
                                   "agent": {"outcome": "completed", "task_id": "fixture-task"}}
            elif key == ("POST", "/config"):
                if self.headers.get("X-Starlight-Control") != "fixture-control-never-display":
                    code, data = 403, {"error": "local control required"}
                else:
                    code, data = 200, {"status": "ok", "changed": payload}
            elif key[0] == "POST" and key[1] in ("/providers/config", "/providers/test"):
                if self.headers.get("X-Starlight-Control") != "fixture-control-never-display":
                    code, data = 403, {"error": "local control required"}
                elif key[1] == "/providers/test":
                    test = {"ok": True, "reachable": True, "native_tools": True, "checked_at": 1234,
                            "elapsed_ms": 8, "message": "Native test call received."}
                    code, data = 200, {"ok": True, "test": test, "settings": state["settings"]}
                else:
                    provider = payload["provider"]
                    item = state["settings"]["providers"][provider]
                    changed = []
                    for field in ("base_url", "model"):
                        if field in payload:
                            item[field] = payload[field]
                            config_field = ("local_url" if provider == "local" else "router_url") if field == "base_url" else provider + "_model"
                            state["settings"]["config"][config_field] = payload[field]
                            changed.append(provider + "." + field)
                    if payload.get("api_key"):
                        item["key_configured"] = True
                        changed.append(provider + ".key")
                    elif payload.get("clear_key"):
                        item["key_configured"] = False
                        changed.append(provider + ".key")
                    if "mode" in payload:
                        state["settings"]["mode"] = "omni" if payload["mode"] == "cloud" else payload["mode"]
                        changed.append("mode")
                    selected = "local" if state["settings"]["mode"] == "local" else "cloud"
                    state["settings"]["active"].update(
                        mode=state["settings"]["mode"], provider=selected,
                        model=state["settings"]["providers"][selected]["model"])
                    code, data = 200, {"ok": True, "settings": state["settings"], "changed": changed}
            else:
                code, data = 404, {"error": "unknown fixture route"}
            raw = data if isinstance(data, bytes) else json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    state["url"] = f"http://127.0.0.1:{server.server_port}"
    state["tmp"] = tmp_path
    monkeypatch.setenv("STARLIGHT_VOICE_URL", state["url"])
    yield state
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def run(runtime, *args, timeout=10, url=None):
    env = {"PATH": os.environ["PATH"], "HOME": str(runtime["tmp"]), "XDG_CONFIG_HOME": str(runtime["tmp"] / "config"),
           "STARLIGHT_PYTHON": sys.executable, "STARLIGHT_VOICE_URL": url or runtime["url"], "PYTHONUTF8": "1", "NO_COLOR": "1"}
    return subprocess.run([str(ROOT / "bin/starlight"), *args], cwd=runtime["tmp"], env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)


def posts(runtime, path):
    return [r for r in runtime["requests"] if r["method"] == "POST" and r["path"] == path]


@pytest.mark.parametrize("words", [("make a Python clock and open it",), ("make", "a", "Python", "clock", "and", "open", "it")])
def test_quoted_and_unquoted_owner_commands_use_runtime(runtime, words):
    result = run(runtime, *words)
    assert result.returncode == 0, result.stderr
    assert "Fixture completed." in result.stdout
    assert posts(runtime, "/chat")[0]["body"] == {"text": "make a Python clock and open it", "wait": True}


def test_shell_metacharacters_remain_user_text(runtime):
    marker = runtime["tmp"] / "must-not-exist"
    prompt = f"explain $(touch {marker}); `touch {marker}` && echo $HOME > {marker}"
    result = run(runtime, prompt)
    assert result.returncode == 0, result.stderr
    assert posts(runtime, "/chat")[0]["body"]["text"] == prompt
    assert not marker.exists()


def test_literal_escape_allows_reserved_words_and_options(runtime):
    result = run(runtime, "--", "status", "--help", "please")
    assert result.returncode == 0, result.stderr
    assert posts(runtime, "/chat")[0]["body"]["text"] == "status --help please"


@pytest.mark.parametrize("prefix", [("chat",), ("llm-chat",), ()])
def test_aliases_and_options_use_same_selected_runtime(runtime, prefix):
    result = run(runtime, *prefix, "--mute", "--zero", "--json", "say", "hi")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["agent"]["outcome"] == "completed"
    assert posts(runtime, "/chat")[0]["body"] == {"text": "say hi", "wait": True, "persona": "zero_two", "speak": False}


def test_options_after_message_start_are_literal_text(runtime):
    result = run(runtime, "chat", "explain", "--version")
    assert result.returncode == 0
    assert posts(runtime, "/chat")[0]["body"]["text"] == "explain --version"


@pytest.mark.parametrize("args", [("--unknown",), ("chat", "--unknown", "hello"), ("chat", "--timeout", "nan", "hello"),
                                   ("status", "--unknown"), ("voice", "nonsense"), ("voice", "mode", "wrong"),
                                   ("test", "wrong"), ("test-wrong",), ("start", "not-a-service"),
                                   ("logs", "all", "--unknown"), ("mic", "wrong"), ("ui", "--unknown"),
                                   ("engine", "--unknown")])
def test_invalid_reserved_arguments_fail_before_actions(runtime, args):
    result = run(runtime, *args)
    assert result.returncode == 2, (args, result.stdout, result.stderr)
    assert not runtime["requests"]


@pytest.mark.parametrize("args", [("--help",), ("provider", "--help"), ("chat", "--help"),
                                   ("start", "--help"), ("ui", "--help"), ("engine", "--help")])
def test_help_never_calls_api_or_starts_commands(runtime, args):
    result = run(runtime, *args)
    assert result.returncode == 0, result.stderr
    assert "usage" in result.stdout.lower()
    assert not runtime["requests"]


@pytest.mark.parametrize("outcome,code", [("completed", 0), ("partial", 3), ("approval", 3), ("cancelled", 3),
                                           ("interrupted", 3), ("uncertain", 3), ("error", 1)])
def test_receipt_outcome_controls_exit_and_display(runtime, outcome, code):
    runtime["overrides"][("POST", "/chat")] = (200, {"status": "ok", "response": "Task result.",
                                                       "agent": {"outcome": outcome, "task_id": "one-task"}})
    result = run(runtime, "do", "the", "task")
    assert result.returncode == code, result.stderr
    assert f"outcome: {outcome}" in result.stderr
    assert "one-task" in result.stderr
    assert len(posts(runtime, "/chat")) == 1


@pytest.mark.parametrize("json_output", [False, True])
def test_sleep_ignored_is_incomplete_without_wake_or_resend(runtime, json_output):
    reply = {"status": "ok", "persona": "zero_two",
             "response": "I'm asleep. Say Moonlight wake up or Zero Two wake up.",
             "intent": "self_sleep_ignored", "agent": None}
    runtime["overrides"][("POST", "/chat")] = (200, reply)
    options = ["--mute"] + (["--json"] if json_output else [])
    result = run(runtime, *options, "open the existing timer")
    assert result.returncode == 3, (result.stdout, result.stderr)
    if json_output:
        assert json.loads(result.stdout) == reply
    else:
        assert result.stdout.strip() == reply["response"]
        assert "not confirmed" in result.stderr
    request, = runtime["requests"]
    assert (request["method"], request["path"]) == ("POST", "/chat")
    assert request["body"] == {"text": "open the existing timer", "wait": True, "speak": False}


@pytest.mark.parametrize("intent,request_text,response", [
    ("self_wake", "Zero Two wake up", "I'm awake."),
    ("self_sleep", "go to sleep", "Going to sleep."),
])
def test_completed_self_control_can_succeed_without_agent_metadata(runtime, intent, request_text, response):
    reply = {"status": "ok", "persona": "zero_two", "response": response,
             "intent": intent, "agent": None}
    runtime["overrides"][("POST", "/chat")] = (200, reply)
    result = run(runtime, "--mute", "--json", request_text)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == reply
    request, = runtime["requests"]
    assert (request["method"], request["path"]) == ("POST", "/chat")
    assert request["body"] == {"text": request_text, "wait": True, "speak": False}


def test_sleep_ignored_does_not_hide_an_explicit_runtime_failure():
    from cli.runtime import chat_exit
    assert chat_exit({"status": "error", "error": "fixture state failure",
                      "intent": "self_sleep_ignored", "response": "Unavailable."}) == 1


@pytest.mark.parametrize("payload", [{"status": "accepted"}, {"status": "ok", "response": ""}])
def test_acknowledgement_or_empty_reply_is_not_success(runtime, payload):
    runtime["overrides"][("POST", "/chat")] = (200, payload)
    result = run(runtime, "do", "something")
    assert result.returncode == 3
    assert "not confirmed" in result.stderr


def test_http_rejection_keeps_error_and_is_not_replayed(runtime):
    runtime["overrides"][("POST", "/chat")] = (503, {"error": "selected provider unavailable"})
    result = run(runtime, "say", "hi")
    assert result.returncode == 1
    assert "selected provider unavailable" in result.stderr
    assert len(posts(runtime, "/chat")) == 1


def test_invalid_response_is_unknown_and_not_replayed(runtime):
    runtime["overrides"][("POST", "/chat")] = (200, b"not JSON")
    result = run(runtime, "say", "hi")
    assert result.returncode == 4
    assert "not retried" in result.stderr
    assert len(posts(runtime, "/chat")) == 1


def test_lost_post_response_is_unknown_and_not_replayed(runtime):
    def drop(handler):
        handler.connection.shutdown(socket.SHUT_RDWR)
        handler.connection.close()
    runtime["overrides"][("POST", "/chat")] = drop
    result = run(runtime, "say", "hi")
    assert result.returncode == 4, result.stderr
    assert "may still be running" in result.stderr
    assert len(posts(runtime, "/chat")) == 1


def test_timeout_does_not_cancel_or_repeat_runtime_work(runtime):
    def delayed(handler):
        time.sleep(1.2)
        return 200, {"status": "ok", "response": "late"}
    runtime["overrides"][("POST", "/chat")] = delayed
    result = run(runtime, "--timeout", "1", "say", "hi")
    assert result.returncode == 4, result.stderr
    assert len(posts(runtime, "/chat")) == 1
    assert all(r["path"] == "/chat" for r in runtime["requests"])


@pytest.mark.parametrize("url", ["https://example.com", "http://localhost:wrong", "http://127.0.0.1:70000",
                                  "http://user:password@localhost:8760", "http://localhost:8760/path", "http://localhost:8760?token=x"])
def test_owner_runtime_override_must_remain_loopback(runtime, url):
    result = run(runtime, "say", "hi", url=url)
    assert result.returncode == 2, result.stderr
    assert not runtime["requests"]


@pytest.mark.parametrize("args", [("provider", "status", "--json"), ("status", "--json")])
def test_status_uses_actual_cloud_config_and_excludes_secrets(runtime, args):
    runtime["settings"]["api_key"] = "fixture-secret"
    runtime["settings"]["active"]["control_token"] = "fixture-control"
    runtime["settings"]["providers"]["cloud"]["api_key"] = "fixture-secret"
    result = run(runtime, *args)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["mode"] == "omni"
    assert data["active"]["model"] == "chosen-cloud-model"
    assert data["providers"]["cloud"]["last_test"] is None
    assert "fixture-secret" not in result.stdout + result.stderr
    assert "fixture-control" not in result.stdout + result.stderr
    assert [(r["method"], r["path"]) for r in runtime["requests"]] == [("GET", "/providers")]


def test_status_distinguishes_configured_from_tested(runtime):
    result = run(runtime, "provider", "status")
    assert result.returncode == 0
    assert "chosen-cloud-model" in result.stdout
    assert "not run for this configuration" in result.stdout
    assert "Model: alive" not in result.stdout


def test_status_invalid_active_provider_is_nonzero(runtime):
    runtime["settings"]["active"]["valid"] = False
    result = run(runtime, "status", "--json")
    assert result.returncode == 1


def test_active_provider_failed_test_is_nonzero(runtime):
    runtime["settings"]["providers"]["cloud"]["last_test"] = {"ok": False, "error": "credentials rejected", "checked_at": 1234}
    result = run(runtime, "provider", "status")
    assert result.returncode == 1
    assert "Last provider test: failed" in result.stdout
    assert "credentials rejected" in result.stdout


def test_inactive_provider_failed_test_does_not_fail_active_status(runtime):
    runtime["settings"]["providers"]["local"]["last_test"] = {"ok": False, "error": "local service stopped", "checked_at": 1234}
    result = run(runtime, "provider", "status")
    assert result.returncode == 0
    assert "local service stopped" in result.stdout


def test_status_api_failure_does_not_claim_local_fallback(runtime):
    runtime["overrides"][("GET", "/providers")] = (503, {"error": "runtime unavailable"})
    result = run(runtime, "status", "--json")
    assert result.returncode == 1
    assert not result.stdout
    assert "runtime unavailable" in result.stderr


@pytest.mark.parametrize("args,mode", [(('provider', 'use', 'cloud'), 'cloud'), (('voice', 'mode', 'both'), 'both')])
def test_mode_selection_is_nonce_guarded_and_does_not_rewrite_endpoints(runtime, args, mode):
    result = run(runtime, *args)
    assert result.returncode == 0, result.stderr
    request = posts(runtime, "/providers/config")[0]
    assert request["body"] == {"provider": "cloud", "mode": mode}
    assert request["control"] == "fixture-control-never-display"
    assert "fixture-control-never-display" not in result.stdout + result.stderr


def test_configure_cloud_selects_it_and_preserves_key_noninteractively(runtime):
    result = run(runtime, "provider", "configure", "cloud", "--model", "new-model", "--json")
    assert result.returncode == 0, result.stderr
    update = posts(runtime, "/providers/config")[0]["body"]
    assert update == {"provider": "cloud", "model": "new-model", "mode": "omni"}
    assert "api_key" not in update and "clear_key" not in update


def test_configure_keep_mode_does_not_select_provider(runtime):
    result = run(runtime, "provider", "configure", "local", "--model", "auto", "--keep-mode")
    assert result.returncode == 0, result.stderr
    assert posts(runtime, "/providers/config")[0]["body"] == {"provider": "local", "model": "auto"}
    assert runtime["settings"]["mode"] == "omni"


def interactive(monkeypatch, secret):
    from cli import provider_commands
    stream = io.StringIO()
    stream.isatty = lambda: True
    monkeypatch.setattr(sys, "stdin", stream)
    monkeypatch.setattr("builtins.input", lambda: "")
    monkeypatch.setattr(provider_commands.getpass, "getpass", lambda prompt: secret)
    return provider_commands


def test_interactive_blank_key_keeps_existing_credential(runtime, monkeypatch, capsys):
    command = interactive(monkeypatch, "")
    assert command.main(["configure", "cloud"]) == 0
    update = posts(runtime, "/providers/config")[0]["body"]
    assert update["mode"] == "omni"
    assert "api_key" not in update and "clear_key" not in update


def test_secure_key_is_sent_only_in_body_and_never_displayed(runtime, monkeypatch, capsys):
    secret = "test-only-secret-never-display"
    command = interactive(monkeypatch, secret)
    assert command.main(["key", "cloud"]) == 0
    assert posts(runtime, "/providers/config")[0]["body"]["api_key"] == secret
    out = capsys.readouterr()
    assert secret not in out.out + out.err


@pytest.mark.parametrize("secret", ["", " \t "])
def test_blank_key_command_does_not_mutate(runtime, monkeypatch, secret):
    command = interactive(monkeypatch, secret)
    assert command.main(["key", "cloud"]) == 0
    assert not posts(runtime, "/providers/config")


def test_clear_key_requires_explicit_flag(runtime):
    result = run(runtime, "provider", "key", "cloud", "--clear")
    assert result.returncode == 0, result.stderr
    assert posts(runtime, "/providers/config")[0]["body"] == {"provider": "cloud", "clear_key": True}


def test_key_in_argv_is_rejected_without_echoing_it(runtime):
    result = run(runtime, "provider", "configure", "cloud", "--api-key", "never-echo-this-value")
    assert result.returncode == 2
    assert "never-echo-this-value" not in result.stdout + result.stderr
    assert not runtime["requests"]


@pytest.mark.parametrize("case", [
    "mode", "model", "base_url", "clear_key", "missing_key_state", "key_endpoint",
    "missing_changed", "wrong_changed", "duplicate_changed", "malformed_changed",
    "error", "partial", "persisted_false",
])
def test_provider_rejects_inconsistent_save_acknowledgement(runtime, case):
    returned = copy.deepcopy(runtime["settings"])
    options = ["provider", "use", "cloud", "--json"]
    changed = ["mode"]
    if case == "mode":
        returned["mode"] = "local"
    elif case == "model":
        options = ["provider", "configure", "cloud", "--model", "requested-model", "--keep-mode", "--json"]
        changed = ["cloud.model"]
    elif case == "base_url":
        options = ["provider", "configure", "cloud", "--base-url", "https://requested.example.invalid/v1", "--keep-mode", "--json"]
        changed = ["cloud.base_url"]
    elif case in ("clear_key", "missing_key_state", "key_endpoint"):
        options = ["provider", "key", "cloud", "--clear", "--json"]
        changed = ["cloud.key"]
        if case == "missing_key_state":
            returned["providers"]["cloud"].pop("key_configured")
        elif case == "key_endpoint":
            returned["providers"]["cloud"]["key_configured"] = False
            returned["providers"]["cloud"]["base_url"] = "https://different.example.invalid/v1"
            returned["config"]["router_url"] = "https://different.example.invalid/v1"
    ack = {"ok": True, "changed": changed, "settings": returned}
    if case == "missing_changed":
        ack.pop("changed")
    elif case == "wrong_changed":
        ack["changed"] = ["local.model"]
    elif case == "duplicate_changed":
        ack["changed"] = ["mode", "mode"]
    elif case == "malformed_changed":
        ack["changed"] = "mode"
    elif case == "error":
        ack["error"] = "fixture partial failure"
    elif case == "partial":
        ack["status"] = "partial"
    elif case == "persisted_false":
        ack["persisted"] = False
    runtime["overrides"][("POST", "/providers/config")] = (200, ack)
    result = run(runtime, *options)
    assert result.returncode == 1, (case, result.stdout, result.stderr)
    assert not result.stdout
    assert "not confirm" in result.stderr.lower()
    request, = posts(runtime, "/providers/config")
    assert request["control"] == "fixture-control-never-display"
    expected_paths = (["/providers"] if options[1] != "use" else []) + ["/permissions", "/providers/config"]
    assert [row["path"] for row in runtime["requests"]] == expected_paths


@pytest.mark.parametrize("field,requested,canonical", [
    ("model", "  requested-model  ", "requested-model"),
    ("base_url", "https://fixture.example.invalid", "https://fixture.example.invalid/v1"),
    ("base_url", "https://fixture.example.invalid/v1/chat/completions/", "https://fixture.example.invalid/v1"),
    ("base_url", "https://fixture.example.invalid/v1/models/", "https://fixture.example.invalid/v1"),
])
def test_provider_save_checks_canonical_requested_values(runtime, field, requested, canonical):
    returned = copy.deepcopy(runtime["settings"])
    returned["config"]["cloud_model" if field == "model" else "router_url"] = canonical
    returned["providers"]["cloud"][field] = canonical
    runtime["overrides"][("POST", "/providers/config")] = (
        200, {"ok": True, "changed": ["cloud." + field], "settings": returned}
    )
    result = run(runtime, "provider", "configure", "cloud",
                 "--model" if field == "model" else "--base-url", requested, "--keep-mode", "--json")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["ok"] is True
    request, = posts(runtime, "/providers/config")
    assert request["body"] == {"provider": "cloud", field: requested}
    assert not posts(runtime, "/providers/test")


def test_local_auto_save_uses_configured_value_instead_of_loaded_model(runtime):
    returned = copy.deepcopy(runtime["settings"])
    returned["config"]["local_model"] = "auto"
    returned["providers"]["local"].update(model="actual-loaded-local-model", configured_model="auto")
    runtime["overrides"][("POST", "/providers/config")] = (
        200, {"ok": True, "changed": ["local.model"], "settings": returned}
    )
    result = run(runtime, "provider", "configure", "local", "--model", "auto", "--keep-mode", "--json")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["settings"]["providers"]["local"]["model"] == "actual-loaded-local-model"
    assert len(posts(runtime, "/providers/config")) == 1


def test_lost_provider_save_response_is_unknown_and_never_resent(runtime):
    def drop(handler):
        handler.connection.shutdown(socket.SHUT_RDWR)
        handler.connection.close()
    runtime["overrides"][("POST", "/providers/config")] = drop
    result = run(runtime, "provider", "use", "cloud", "--json")
    assert result.returncode == 4, result.stderr
    assert not result.stdout and "not retried" in result.stderr
    assert [row["path"] for row in runtime["requests"]] == ["/permissions", "/providers/config"]


def test_failed_key_acknowledgement_does_not_display_the_credential(runtime, monkeypatch, capsys):
    secret = "synthetic-key-not-for-display"
    command = interactive(monkeypatch, secret)
    runtime["overrides"][("POST", "/providers/config")] = (
        200, {"ok": True, "changed": [], "settings": runtime["settings"]}
    )
    assert command.main(["key", "cloud", "--json"]) == 1
    captured = capsys.readouterr()
    assert secret not in captured.out + captured.err
    assert not captured.out
    request, = posts(runtime, "/providers/config")
    assert request["body"]["api_key"] == secret


def telemetry():
    return {"instance_id": "fixture-runtime-a", "generated_at": "2026-12-14T15:56:43.123456+00:00", "sequence": 17}


def test_provider_status_preserves_only_validated_public_telemetry(runtime):
    stamp = telemetry()
    runtime["settings"]["telemetry"] = {
        **stamp, "api_key": "must-not-display", "prompt": "must-not-export",
    }
    result = run(runtime, "provider", "status", "--json")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["telemetry"] == stamp
    assert "must-not-display" not in result.stdout and "must-not-export" not in result.stdout


@pytest.mark.parametrize("field,value", [
    ("instance_id", ""),
    ("instance_id", "bad\nidentity"),
    ("instance_id", {"private": "must-not-export"}),
    ("sequence", True),
    ("sequence", -1),
    ("sequence", "17"),
    ("generated_at", "not-a-time"),
    ("generated_at", "2026-12-14\x7f15:56:43+00:00"),
    ("generated_at", "2026-12-14T15:56:43"),
])
def test_status_does_not_invent_freshness_from_invalid_telemetry(runtime, field, value):
    runtime["settings"]["telemetry"] = {**telemetry(), field: value}
    result = run(runtime, "status", "--json")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["telemetry"] is None
    assert "must-not-export" not in result.stdout


def test_status_retains_new_runtime_identity_with_its_reset_sequence(runtime):
    runtime["settings"]["telemetry"] = telemetry()
    first = run(runtime, "status", "--json")
    restarted = {"instance_id": "fixture-runtime-b", "generated_at": "2026-12-14T15:57:01+00:00", "sequence": 1}
    runtime["settings"]["telemetry"] = restarted
    second = run(runtime, "status", "--json")
    assert first.returncode == second.returncode == 0
    assert json.loads(first.stdout)["telemetry"] == telemetry()
    assert json.loads(second.stdout)["telemetry"] == restarted


def test_text_status_displays_snapshot_identity_and_original_timestamp(runtime):
    runtime["settings"]["telemetry"] = telemetry()
    result = run(runtime, "provider", "status")
    assert result.returncode == 0, result.stderr
    assert telemetry()["instance_id"] in result.stdout
    assert telemetry()["generated_at"] in result.stdout
    assert "sequence 17" in result.stdout


def test_old_snapshot_without_telemetry_keeps_freshness_unavailable(runtime):
    result = run(runtime, "status", "--json")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["telemetry"] is None


def test_provider_rejected_write_is_not_retried(runtime):
    runtime["overrides"][("POST", "/providers/config")] = (403, {"error": "stale local control token"})
    result = run(runtime, "provider", "use", "cloud")
    assert result.returncode == 1
    assert len(posts(runtime, "/providers/config")) == 1


@pytest.mark.parametrize("ok", [True, False])
def test_explicit_provider_test_returns_real_result_without_mode_change(runtime, ok):
    runtime["overrides"][("POST", "/providers/test")] = (200, {
        "ok": ok, "test": {"ok": ok, "reachable": ok, "native_tools": ok, "checked_at": 1234,
                          "message": "fixture result"}, "settings": runtime["settings"]})
    before = copy.deepcopy(runtime["settings"])
    result = run(runtime, "provider", "test", "cloud", "--json")
    assert result.returncode == (0 if ok else 1), result.stderr
    assert json.loads(result.stdout)["test"]["ok"] is ok
    assert runtime["settings"] == before
    assert len(posts(runtime, "/providers/test")) == 1


def test_cockpit_dispatch_and_exit_code_are_preserved(monkeypatch):
    from cli import switchboard
    calls = []
    monkeypatch.setattr(switchboard, "main", lambda argv: calls.append(argv) or 7)
    spec = importlib.util.spec_from_file_location("starlight_cli_entry", ROOT / "main.py")
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    assert entry.main(["cockpit", "moonlight"]) == 7
    assert calls == [["cockpit", "moonlight"]]


def run_node(runtime, *args, registered_python=False):
    if not shutil.which("node"):
        pytest.skip("Node is not installed")
    env = {"PATH": os.environ["PATH"], "HOME": str(runtime["tmp"]), "XDG_CONFIG_HOME": str(runtime["tmp"] / "config"),
           "STARLIGHT_ROOT": str(ROOT), "STARLIGHT_VOICE_URL": runtime["url"], "NO_COLOR": "1"}
    if not registered_python:
        env["STARLIGHT_PYTHON"] = sys.executable
    return subprocess.run(["node", str(ROOT / "packages/cli/bin/starlight.mjs"), *args], cwd=runtime["tmp"], env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)


def test_npm_launcher_preserves_command_and_partial_exit(runtime):
    runtime["overrides"][("POST", "/chat")] = (200, {"status": "ok", "response": "Part complete.", "agent": {"outcome": "partial"}})
    result = run_node(runtime, "--mute", "make", "a", "program")
    assert result.returncode == 3, result.stderr
    assert posts(runtime, "/chat")[0]["body"] == {"text": "make a program", "wait": True, "speak": False}


def test_npm_launcher_does_not_use_another_checkouts_interpreter(runtime):
    registration = runtime["tmp"] / "config/starlight/installation.json"
    registration.parent.mkdir(parents=True)
    registration.write_text(json.dumps({"root": str(runtime["tmp"] / "other-checkout"), "python": "/bin/false"}))
    result = run_node(runtime, "say", "hi", registered_python=True)
    assert result.returncode == 0, result.stderr
    assert len(posts(runtime, "/chat")) == 1


@pytest.mark.parametrize("args,code", [(('up', '--help'), 0), (('hud', '--help'), 0), (('up', '--wrong'), 2)])
def test_npm_help_or_bad_arguments_do_not_start_services(runtime, args, code):
    result = run_node(runtime, *args)
    assert result.returncode == code, result.stderr
    assert "Usage:" in result.stdout + result.stderr
    assert not runtime["requests"]


@pytest.mark.parametrize("choice,enabled", [("on", True), ("off", False)])
def test_voice_wake_uses_nonce_and_requires_confirmed_receipt(runtime, choice, enabled):
    result = run(runtime, "voice", "wake", choice)
    assert result.returncode == 0, result.stderr
    assert [(r["method"], r["path"]) for r in runtime["requests"]] == [("GET", "/permissions"), ("POST", "/config")]
    request = posts(runtime, "/config")[0]
    assert request["body"] == {"wake_enabled": enabled}
    assert request["control"] == "fixture-control-never-display"
    assert "fixture-control-never-display" not in result.stdout + result.stderr


def test_rejected_voice_write_has_nonzero_exit_and_no_success_message(runtime):
    runtime["overrides"][("POST", "/config")] = (403, {"error": "stale control token"})
    result = run(runtime, "voice", "wake", "on")
    assert result.returncode == 1, result.stderr
    assert "Wake detection enabled" not in result.stdout
    assert len(posts(runtime, "/config")) == 1


def test_voice_write_without_matching_ack_is_not_success(runtime):
    runtime["overrides"][("POST", "/config")] = (200, {"status": "ok", "changed": {"wake_enabled": False}})
    result = run(runtime, "voice", "wake", "on")
    assert result.returncode == 1, result.stderr
    assert "not confirmed" in result.stderr
    assert "Wake detection enabled" not in result.stdout


def test_lost_voice_write_response_is_not_replayed(runtime):
    def drop(handler):
        handler.connection.shutdown(socket.SHUT_RDWR)
        handler.connection.close()
    runtime["overrides"][("POST", "/config")] = drop
    result = run(runtime, "voice", "wake", "off")
    assert result.returncode == 4, result.stderr
    assert "Wake detection disabled" not in result.stdout
    assert len(posts(runtime, "/config")) == 1


def test_direct_voice_mode_control_preserves_state_file_and_alias(runtime, monkeypatch, capsys):
    from engines.voice import realtime_voice
    mode_path = runtime["tmp"] / "voice-mode"
    mode_path.write_text("local")
    monkeypatch.setattr(realtime_voice, "MODE_FILE", str(mode_path))
    assert realtime_voice.handle_cli("mode", "cloud") == 0
    assert posts(runtime, "/config")[0]["body"] == {"llm_mode": "omni"}
    assert mode_path.read_text() == "local"  # only the live API is authorized to persist this write


def test_each_voice_setting_write_gets_a_fresh_nonce(runtime):
    from engines.voice import realtime_voice
    assert realtime_voice.handle_cli("wake", "on") == 0
    assert realtime_voice.handle_cli("wake", "off") == 0
    assert [r["path"] for r in runtime["requests"]] == ["/permissions", "/config", "/permissions", "/config"]


def test_voice_status_uses_selected_provider_without_gateway_probe(runtime, monkeypatch):
    from engines.voice import realtime_voice
    calls = []
    monkeypatch.setattr(realtime_voice.subprocess, "run", lambda command, **kwargs:
                        calls.append(command) or subprocess.CompletedProcess(command, 0, "active\n", ""))
    monkeypatch.setattr(realtime_voice, "gpu_status", lambda: "managed GPU services")
    output, code = realtime_voice.voice_status(return_code=True)
    assert code == 0
    assert "chosen-cloud-model" in output
    assert "https://cloud.example.invalid/v1" in output
    assert "not run for this configuration" in output
    assert "MiniCPM" not in output
    assert all(command[0] == "systemctl" for command in calls)
    assert [r["path"] for r in runtime["requests"]] == ["/providers"]


def test_provider_status_shows_observed_request_and_actual_running_model(runtime):
    runtime["settings"]["last_request"] = {"provider": "cloud", "base_url": "https://cloud.example.invalid/v1",
        "model": "chosen-cloud-model", "ok": True, "checked_at": "2026-12-13T08:00:00+00:00",
        "api_key": "must-not-display", "prompt": "must-not-export"}
    runtime["settings"]["running_tasks"] = [{"id": "running-task", "provider": "local", "model": "frozen-local-model",
        "display_model": "Loaded local model", "status": "running", "prompt": "must-not-export"}]
    result = run(runtime, "provider", "status", "--json")
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["last_request"]["ok"] is True
    assert data["running_tasks"][0]["provider"] == "local"
    assert "must-not-display" not in result.stdout
    assert "must-not-export" not in result.stdout
    result = run(runtime, "provider", "status")
    assert "Configured provider: cloud" in result.stdout
    assert "Last observed request: cloud | chosen-cloud-model | succeeded" in result.stdout
    assert "Running task running-task: local | Loaded local model | running" in result.stdout


@pytest.mark.parametrize("model", ["chosen-cloud-model", "previous-model"])
def test_observed_failure_is_distinct_from_a_current_configuration_test(runtime, model):
    runtime["settings"]["last_request"] = {"provider": "cloud", "base_url": "https://cloud.example.invalid/v1",
        "model": model, "ok": False, "error": {"code": "authentication_failed", "message": "Endpoint rejected authentication."}}
    result = run(runtime, "provider", "status")
    assert result.returncode == 0, result.stderr
    assert "Endpoint rejected authentication." in result.stdout
    assert "Last observed request: cloud" in result.stdout
    assert "Last provider test: not run for this configuration" in result.stdout


@pytest.mark.parametrize("mode,provider", [("local", "local"), ("omni", "cloud"), ("both", "cloud")])
def test_legacy_llm_diagnostic_uses_selected_config_once(runtime, mode, provider):
    runtime["settings"]["mode"] = mode
    before = copy.deepcopy(runtime["settings"])
    result = run(runtime, "test", "llm")
    assert result.returncode == 0, result.stderr
    assert f"{provider.capitalize()} provider test: passed" in result.stdout
    assert [r["path"] for r in runtime["requests"]] == ["/providers", "/permissions", "/providers/test"]
    request, = posts(runtime, "/providers/test")
    assert request["body"] == {"provider": provider}
    assert request["control"] == "fixture-control-never-display"
    assert runtime["settings"] == before


@pytest.mark.parametrize("argv,provider", [(("test", "llm", "local"), "local"), (("test-llm", "cloud"), "cloud")])
def test_explicit_legacy_llm_diagnostic_does_not_switch_selection(runtime, argv, provider):
    before = copy.deepcopy(runtime["settings"])
    result = run(runtime, *argv)
    assert result.returncode == 0, result.stderr
    assert [r["path"] for r in runtime["requests"]] == ["/permissions", "/providers/test"]
    assert posts(runtime, "/providers/test")[0]["body"] == {"provider": provider}
    assert runtime["settings"] == before


@pytest.mark.parametrize("argv", [("test", "llm", "a legacy custom prompt"), ("test-llm", "both"), ("test", "llm", "--invalid")])
def test_legacy_llm_diagnostic_invalid_arguments_have_no_actions(runtime, argv):
    result = run(runtime, *argv)
    assert result.returncode == 2
    assert "Usage:" in result.stderr
    assert runtime["requests"] == []


def test_legacy_llm_diagnostic_preserves_failed_exit_and_does_not_retry(runtime):
    runtime["overrides"][("POST", "/providers/test")] = (200, {
        "ok": False, "test": {"ok": False, "error": {"message": "Endpoint rejected authentication."}},
        "settings": runtime["settings"]})
    result = run(runtime, "test", "llm")
    assert result.returncode == 1
    assert "Endpoint rejected authentication." in result.stdout
    assert len(posts(runtime, "/providers/test")) == 1
    assert not posts(runtime, "/providers/config")


def test_legacy_llm_diagnostic_unknown_selection_never_guesses_provider(runtime):
    runtime["settings"]["mode"] = "unexpected-mode"
    result = run(runtime, "test", "llm")
    assert result.returncode == 1
    assert "unknown provider selection" in result.stderr
    assert not posts(runtime, "/providers/test")


def test_provider_status_keeps_requested_and_reported_models_separate(runtime):
    runtime["settings"]["last_request"] = {"provider": "cloud", "model": "requested-alias",
        "requested_model": "requested-alias", "reported_model": "actual-gateway-model", "ok": True,
        "api_key": "must-not-export", "raw_response": {"content": "private-output"}}
    result = run(runtime, "provider", "status", "--json")
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)["last_request"]
    assert observed["requested_model"] == "requested-alias"
    assert observed["reported_model"] == "actual-gateway-model"
    assert "must-not-export" not in result.stdout and "private-output" not in result.stdout
    result = run(runtime, "provider", "status")
    assert "Configured provider: cloud | model: chosen-cloud-model" in result.stdout
    assert "Last observed request: cloud | requested-alias | succeeded" in result.stdout
    assert "Reported model: actual-gateway-model" in result.stdout


@pytest.mark.parametrize("reported", [{"api_key": "must-not-display"}, "bad\nmodel", "x" * 301])
def test_provider_status_rejects_malformed_reported_model_labels(runtime, reported):
    runtime["settings"]["last_request"] = {"provider": "cloud", "model": "chosen-cloud-model", "reported_model": reported, "ok": True}
    result = run(runtime, "provider", "status", "--json")
    assert result.returncode == 0
    assert "reported_model" not in json.loads(result.stdout)["last_request"]


def test_legacy_llm_help_uses_configured_provider_labels(runtime):
    result = run(runtime, "test", "llm", "--help")
    assert result.returncode == 0
    assert "test llm [local|cloud]" in result.stdout
    assert "Local Qwen2.5-3B + Cloud OmniRouter" not in result.stdout
    assert not runtime["requests"]


@pytest.mark.parametrize("args,code", [(('up', '--help'), 0), (('hud', '-h'), 0),
                                      (('up', '--wrong'), 2), (('hud', 'extra'), 2)])
def test_canonical_hud_commands_help_and_invalid_args_never_call_model(runtime, args, code):
    result = run(runtime, *args)
    assert result.returncode == code, result.stderr
    assert "Usage:" in result.stdout + result.stderr
    assert not runtime["requests"]


@pytest.mark.parametrize("command", ["up", "hud"])
def test_canonical_hud_commands_delegate_to_same_node_launcher(monkeypatch, command):
    spec = importlib.util.spec_from_file_location("starlight_cli_entry", ROOT / "main.py")
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    calls = []
    monkeypatch.setattr(entry.subprocess, "run", lambda argv, **kwargs:
                        calls.append((argv, kwargs)) or subprocess.CompletedProcess(argv, 7))
    assert entry.main([command]) == 7
    assert calls == [(["node", str(ROOT / "packages/cli/bin/starlight.mjs"), command], {"cwd": str(ROOT)})]


def test_canonical_hud_commands_fail_clearly_when_node_is_unavailable(monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("starlight_cli_entry", ROOT / "main.py")
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    def absent(*args, **kwargs):
        raise FileNotFoundError("fixture missing Node")
    monkeypatch.setattr(entry.subprocess, "run", absent)
    assert entry.main(["hud"]) == 1
    assert "could not start" in capsys.readouterr().err


def test_explicit_literal_escape_still_allows_hud_as_user_text(runtime):
    result = run(runtime, "--", "hud")
    assert result.returncode == 0, result.stderr
    assert posts(runtime, "/chat")[0]["body"]["text"] == "hud"


def test_chat_result_read_only_retrieves_lost_response(runtime):
    ident="a"*32
    path="/chat/result?id="+ident
    runtime["overrides"][("GET",path)]=(200,{"request_id":ident,"request_state":"finished",
        "result":{"status":"ok","response":"Recovered exact result.","agent":{"outcome":"completed","task_id":"a"*12}}})
    result=run(runtime,"chat","--result",ident,"--json")
    assert result.returncode==0 and json.loads(result.stdout)["response"]=="Recovered exact result."
    assert not posts(runtime,"/chat")
    assert runtime["requests"][-1]["control"]=="fixture-control-never-display"


@pytest.mark.parametrize("state,code",[("running",3),("unknown",4),("unavailable",4)])
def test_chat_result_preserves_uncertainty(runtime,state,code):
    ident="b"*32
    path="/chat/result?id="+ident
    runtime["overrides"][("GET",path)]=(200,{"request_id":ident,"request_state":state})
    result=run(runtime,"chat","--result",ident)
    assert result.returncode==code and state in result.stderr
    assert not posts(runtime,"/chat")
