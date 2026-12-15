"""Small, single-request client for the local Starlight owner API.

No prompt is passed to a shell. A lost POST response is never retried: the
engine may already have performed the requested action.
"""
from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8760"
MAX_RESPONSE = 2 * 1024 * 1024


class CLIError(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def api_url():
    value = os.environ.get("STARLIGHT_VOICE_URL", DEFAULT_URL).rstrip("/")
    try:
        parsed = urllib.parse.urlsplit(value)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        raise CLIError("STARLIGHT_VOICE_URL must be a loopback HTTP URL", 2) from None
    try:
        local = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = False
    if (not local or parsed.scheme not in ("http", "https") or parsed.username
            or parsed.password or parsed.path or parsed.query or parsed.fragment
            or (port is not None and not 1 <= port <= 65535)):
        raise CLIError("STARLIGHT_VOICE_URL must be a loopback HTTP URL", 2)
    return value


def request_json(path, *, payload=None, timeout=5, control=False, request_id=None):
    """Make exactly one API request; permission nonce reads are separate GETs."""
    if not path.startswith("/") or path.startswith("//"):
        raise CLIError("Invalid runtime API path", 2)
    headers = {"Accept": "application/json"}
    if request_id is not None:
        if not isinstance(request_id,str) or not re.fullmatch(r"[0-9a-f]{32}",request_id):
            raise CLIError("Invalid chat request ID",2)
        headers["X-Starlight-Request-ID"]=request_id
    if control:
        token = request_json("/permissions", timeout=5).get("control_token")
        if not isinstance(token, str) or not token or "\n" in token or "\r" in token:
            raise CLIError("The runtime did not provide a local control token")
        headers["X-Starlight-Control"] = token
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(api_url() + path, data=body, headers=headers,
                                 method="POST" if body is not None else "GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(req, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise CLIError("Runtime response exceeded the CLI limit; outcome not confirmed", 4 if body else 1)
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("expected JSON object")
        return data
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            error = json.loads(exc.read(8192)).get("error")
            if isinstance(error, str):
                detail = ": " + error[:400]
        except (OSError, ValueError, AttributeError):
            pass
        raise CLIError(f"Runtime HTTP {exc.code}{detail}. Request not retried.") from None
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError, http.client.HTTPException) as exc:
        reason = getattr(exc, "reason", exc)
        if body is not None and not isinstance(reason, ConnectionRefusedError):
            raise CLIError("No final runtime response was received. The request may still be running "
                           "or may have taken effect; it was not retried. Check Starlight before sending it again.", 4) from None
        raise CLIError("Starlight runtime is unavailable. Check `starlight voice status` "
                       "or start it with `starlight voice start`.") from None
    except (ValueError, UnicodeError):
        raise CLIError("Runtime returned invalid JSON; outcome not confirmed. Request not retried.",
                       4 if body is not None else 1) from None


def chat_exit(data):
    agent = data.get("agent") if isinstance(data.get("agent"), dict) else {}
    outcome = agent.get("outcome") or data.get("outcome")
    if data.get("error") or outcome in ("error", "failed") or data.get("status") == "error":
        return 1
    # Sleep mode acknowledged the request without executing it.
    if data.get("intent") == "self_sleep_ignored":
        return 3
    if data.get("aborted") or outcome in ("partial", "approval", "cancelled", "interrupted", "unknown", "uncertain"):
        return 3
    if outcome and outcome not in ("completed", "complete", "success"):
        return 3
    if data.get("status") != "ok":
        return 3
    if outcome == "completed" or (isinstance(data.get("response"), str) and data["response"].strip()):
        return 0
    return 3


def send_chat(text, *, persona=None, speak=None, json_output=False, timeout=300):
    if not text.strip():
        raise CLIError("A nonempty command is required", 2)
    payload = {"text": text, "wait": True}
    if persona is not None:
        payload["persona"] = persona
    if speak is not None:
        payload["speak"] = speak
    request_id=secrets.token_hex(16)
    try:
        data = request_json("/chat", payload=payload, timeout=timeout, request_id=request_id)
    except CLIError as exc:
        if exc.code==4:
            raise CLIError(str(exc)+f" Request ID: {request_id}. Inspect with starlight chat --result {request_id}",4) from None
        raise
    except KeyboardInterrupt:
        print(f"Request ID: {request_id}. Inspect with starlight chat --result {request_id}",file=sys.stderr)
        raise
    return show_chat(data,json_output=json_output)


def show_chat(data,*,json_output=False):
    code = chat_exit(data)
    if json_output:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        response = data.get("response")
        if isinstance(response, str) and response.strip():
            print(response)
        agent = data.get("agent") if isinstance(data.get("agent"), dict) else {}
        outcome = agent.get("outcome") or data.get("outcome")
        task_id = agent.get("task_id") or data.get("task_id")
        if outcome or task_id or code:
            label = outcome or ("error" if code == 1 else "not confirmed" if code else "completed")
            suffix = f" | task {task_id}" if task_id else ""
            print(f"Starlight outcome: {label}{suffix}", file=sys.stderr)
        if data.get("error"):
            print(str(data["error"])[:500], file=sys.stderr)
        if outcome == "approval":
            print("Review the pending action in Settings → Review pending, or `starlight desktop pending`.", file=sys.stderr)
    return code


def fetch_chat_result(ident,*,json_output=False,timeout=5):
    if not re.fullmatch(r"[0-9a-f]{32}",ident):
        raise CLIError("Provide the exact 32-character chat request ID",2)
    view=request_json("/chat/result?id="+ident,control=True,timeout=min(timeout,10))
    if view.get("request_id")!=ident:
        raise CLIError("Runtime returned a mismatched chat receipt; outcome unknown",4)
    state=view.get("request_state")
    if state=="finished" and isinstance(view.get("result"),dict):
        return show_chat(view["result"],json_output=json_output)
    if json_output:
        print(json.dumps(view,ensure_ascii=False,indent=2))
    else:
        print(f"Request {ident}: {state or 'unknown'}. No command was resent.",file=sys.stderr)
        if state=="finished_metadata":
            receipt=view.get("receipt") or {}
            print("The service retained completion metadata, not the original reply.",file=sys.stderr)
            if receipt.get("outcome"):print("Recorded outcome: "+str(receipt["outcome"]),file=sys.stderr)
            if receipt.get("task_id"):print("Task ID: "+str(receipt["task_id"]),file=sys.stderr)
        elif state=="interrupted":
            print("The runtime restarted before a final receipt was recorded. Verify actual effects before any new request.",file=sys.stderr)
    return 3 if state in ("running","finished_metadata") else 4


def _timeout(value):
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("timeout must be a number") from None
    if not 1 <= number <= 1800:
        raise argparse.ArgumentTypeError("timeout must be between 1 and 1800 seconds")
    return number


def chat_cli(argv=None, *, literal=False):
    parser = argparse.ArgumentParser(
        prog="starlight chat", description="Send a command through the currently selected Starlight provider.",
        epilog="Put CLI options before the message. Use `starlight -- <message>` for literal text, "
               "including text beginning with a reserved command. Exit: 0 complete, 1 failed, "
               "2 invalid arguments, 3 partial/pending, 4 unknown response, 130 interrupted wait.")
    voices = parser.add_mutually_exclusive_group()
    voices.add_argument("--zero", dest="persona", action="store_const", const="zero_two")
    voices.add_argument("--moonlight", dest="persona", action="store_const", const="moonlight")
    speech = parser.add_mutually_exclusive_group()
    speech.add_argument("--mute", dest="speak", action="store_false")
    speech.add_argument("--speak", dest="speak", action="store_true")
    parser.set_defaults(speak=None)
    parser.add_argument("--json", action="store_true", help="print the complete result and preserve its exit status")
    parser.add_argument("--result",metavar="ID",help="read the result of a previously submitted chat; never resends it")
    parser.add_argument("--timeout", type=_timeout, default=300, help="seconds to wait; timeout never resends the command")
    parser.add_argument("message", nargs=argparse.REMAINDER)
    args = parser.parse_args((["--"] if literal else []) + list(argv or []))
    words = args.message
    if words[:1] == ["--"]:
        words = words[1:]
    try:
        if args.result is not None:
            if words or args.persona is not None or args.speak is not None:
                raise CLIError("--result is a read-only lookup; do not include a new message or voice options",2)
            return fetch_chat_result(args.result,json_output=args.json,timeout=args.timeout)
        if words:
            return send_chat(" ".join(words), persona=args.persona, speak=args.speak,
                             json_output=args.json, timeout=args.timeout)
        if literal or not sys.stdin.isatty() or args.json:
            parser.error("a message is required in a noninteractive terminal")
        print("Starlight chat. The active provider and voice settings are used. Type /exit to leave.")
        result = 0
        while True:
            try:
                text = input("starlight> ")
            except EOFError:
                return result
            if text.strip().lower() in ("exit", "quit", "/exit", "/quit"):
                return result
            if not text.strip():
                continue
            try:
                result = send_chat(text, persona=args.persona, speak=args.speak, timeout=args.timeout)
            except CLIError as exc:
                print(str(exc), file=sys.stderr)
                result = exc.code
    except CLIError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code
    except KeyboardInterrupt:
        print("Stopped waiting. Any submitted engine task may still be running; it was not retried.", file=sys.stderr)
        return 130
