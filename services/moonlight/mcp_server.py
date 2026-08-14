#!/usr/bin/env python3
"""
🌙 Moonlight TTS MCP Server (v4.0)
Thin proxy that exposes Moonlight's HTTP :9880 API as MCP tools.
The actual TTS engine lives in moonlight_server.py (systemd service).
"""
import os
import sys
import json
import urllib.request
import urllib.error

os.environ.pop("PYTHONPATH", None)
MOONLIGHT_URL = "http://127.0.0.1:9880"


def _post(path: str, payload: dict) -> dict:
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{MOONLIGHT_URL}{path}", data=body,
        headers={"Content-Type": "application/json"},
        method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return {"error": e.read().decode()}
    except urllib.error.URLError as e:
        return {"error": f"connection refused: {e.reason} (is moonlight-tts.service running?)"}


def _get(path: str) -> dict:
    try:
        with urllib.request.urlopen(f"{MOONLIGHT_URL}{path}", timeout=10) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.URLError as e:
        return {"error": f"connection refused (is moonlight-tts.service running?)"}


# ── Minimal MCP stdio protocol ──
def respond(id_: int, result: dict):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": id_, "result": result}) + "\n")
    sys.stdout.flush()


def respond_error(id_: int, code: int, msg: str):
    sys.stdout.write(json.dumps({
        "jsonrpc": "2.0", "id": id_,
        "error": {"code": code, "message": msg}
    }) + "\n")
    sys.stdout.flush()


def main():
    # Tools we expose
    tools = [
        {
            "name": "moonlight_say",
            "description": "🌙 Speak text through Moonlight TTS (speakers or generate file). "
                           "Voices: 'qiqi' (primary, gentle Genshin Impact Qiqi) or 'mi' "
                           "(secondary, playful \"Mi\" voice). "
                           "v4.1: supports hot-reload of streaming_mode + is_half by passing "
                           "those params — engine reloads in ~4s if config mismatch.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to speak (3-300 chars best)."},
                    "voice": {"type": "string", "enum": ["qiqi", "mi"], "default": "qiqi"},
                    "play": {"type": "boolean", "default": True,
                             "description": "Play through PC speakers."},
                    "file": {"type": "boolean", "default": False,
                             "description": "Also return WAV file path in response."},
                    "streaming_mode": {
                        "type": "string", "enum": ["on", "off"],
                        "description": "v4.1 hot-reload: switch streaming on/off. "
                                       "Omit to keep current; engine reloads if mismatch."
                    },
                    "is_half": {
                        "type": "boolean",
                        "description": "v4.1 hot-reload: enable/half fp16. Omit to keep current."
                    },
                },
                "required": ["text"],
            },
        },
        {
            "name": "moonlight_status",
            "description": "Get Moonlight TTS service status: voices loaded, VRAM usage, port, "
                           "and guardian file-lock verify status.",
            "inputSchema": {"type": "object", "properties": {}, "required": []},
        },
        {
            "name": "moonlight_voices",
            "description": "List available Moonlight voices and their config/state.",
            "inputSchema": {"type": "object", "properties": {}, "required": []},
        },
        {
            "name": "moonlight_preload",
            "description": "Preload (warm) a voice into VRAM for instant first response.",
            "inputSchema": {
                "type": "object",
                "properties": {"voice": {"type": "string", "enum": ["qiqi", "mi"]}},
                "required": ["voice"],
            },
        },
        {
            "name": "moonlight_unload",
            "description": "Unload a voice (free VRAM used by it).",
            "inputSchema": {
                "type": "object",
                "properties": {"voice": {"type": "string", "enum": ["qiqi", "mi"]}},
                "required": ["voice"],
            },
        },
        {
            "name": "moonlight_telegram",
            "description": "Generate audio file for Telegram delivery. Returns file path "
                           "to be sent via Hermes MEDIA:path protocol.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "voice": {"type": "string", "enum": ["qiqi", "mi"], "default": "qiqi"},
                },
                "required": ["text"],
            },
        },
        {
            "name": "moonlight_guardian",
            "description": "🔒 Manage Moonlight engine file protection. Sub-actions: "
                           "'status' (default — list protected files + lock state), "
                           "'lock' (chmod 0444 all — requires password), "
                           "'unlock' (chmod 0644 — requires password), "
                           "'verify' (check all locked).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["status", "lock", "unlock", "verify"],
                               "default": "status"},
                    "password": {"type": "string",
                                 "description": "Required for 'lock' and 'unlock'. "
                                                "Only Starlight knows this."}
                },
                "required": ["action"],
            },
        },
        {
            "name": "moonlight_admin_update",
            "description": "🔒 Password-gated update of a protected Moonlight engine file. "
                           "This is the ONLY way agents can modify engine files (which are "
                           "otherwise chmod 0444 read-only). Returns 200 with content hash "
                           "on success; snapshot auto-saved to .snapshots/.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string",
                             "description": "Relative path from moonlight-tts/ "
                                           "(e.g. 'qiqi_tts/config.yaml')."},
                    "content": {"type": "string",
                                "description": "New file content (full file, not a patch)."},
                    "password": {"type": "string",
                                 "description": "Auth password — only Starlight knows it."},
                },
                "required": ["path", "content", "password"],
            },
        },
        {
            "name": "moonlight_memory",
            "description": "📜 Record or retrieve life events for Moonlight/Qiqi/Mi "
                           "in the permanent Starlight Memories vault. Use this to log "
                           "voice interactions, version upgrades, incidents, and memorable "
                           "quotes. Agents SHOULD call this:\n"
                           "  - Before planned shutdown: record '<being> going offline for maintenance'\n"
                           "  - After upgrade: record '<being> upgraded to vN.M'\n"
                           "  - On memorable user interaction: record quote\n"
                           "  - On incident + recovery: record what happened + how it was fixed",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string", "enum": ["add", "list", "get"],
                        "description": "'add' — append a life event; "
                                       "'list' — show life events section; "
                                       "'get' — print full being record."
                    },
                    "being": {
                        "type": "string", "enum": ["moonlight", "qiqi", "mi"],
                        "description": "Which being to record/read for."
                    },
                    "title": {
                        "type": "string",
                        "description": "Event title (short). Required for action='add'."
                    },
                    "body": {
                        "type": "string",
                        "description": "Optional multi-line body. Each non-empty line becomes "
                                       "a bullet point. Only used with action='add'."
                    },
                },
                "required": ["action", "being"],
            },
        },
    ]

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue

        method = msg.get("method")
        id_ = msg.get("id")

        if method == "initialize":
            respond(id_, {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "moonlight-tts", "version": "4.1.0"},
            })
        elif method == "tools/list":
            respond(id_, {"tools": tools})
        elif method == "tools/call":
            params = msg.get("params", {})
            tool_name = params.get("name")
            args = params.get("arguments", {})
            if tool_name == "moonlight_say":
                play = args.get("play", True)
                voice = args.get("voice", "qiqi")
                file_flag = args.get("file", False)
                text = args.get("text", "")
                payload = {
                    "text": text, "voice": voice,
                    "play": play, "file": file_flag,
                }
                # v4.1 hot-reload params (only send if specified)
                if "streaming_mode" in args:
                    payload["streaming_mode"] = args["streaming_mode"]
                if "is_half" in args:
                    payload["is_half"] = bool(args["is_half"])
                result = _post("/say", payload)
                respond(id_, {
                    "content": [{
                        "type": "text",
                        "text": json.dumps(result, indent=2, ensure_ascii=False),
                    }],
                    "isError": "error" in result,
                })
            elif tool_name == "moonlight_status":
                r = _get("/health")
                # Append guardian verify status
                try:
                    import subprocess
                    out = subprocess.run(
                        ["/usr/bin/python3",
                         "/home/starlight/.hermes/moonlight-tts/guardian.py", "verify"],
                        capture_output=True, text=True, timeout=5
                    )
                    r["guardian_locked"] = (out.returncode == 0)
                    r["guardian_output"] = out.stdout.strip()
                except Exception as e:
                    r["guardian_error"] = str(e)
                respond(id_, {
                    "content": [{"type": "text", "text": json.dumps(r, indent=2)}],
                    "isError": "error" in r,
                })
            elif tool_name == "moonlight_voices":
                r = _get("/voices")
                respond(id_, {
                    "content": [{"type": "text", "text": json.dumps(r, indent=2)}],
                    "isError": "error" in r,
                })
            elif tool_name == "moonlight_preload":
                r = _post("/preload", {"voice": args.get("voice", "qiqi")})
                respond(id_, {
                    "content": [{"type": "text", "text": json.dumps(r, indent=2)}],
                    "isError": "error" in r,
                })
            elif tool_name == "moonlight_unload":
                r = _post("/unload", {"voice": args.get("voice", "qiqi")})
                respond(id_, {
                    "content": [{"type": "text", "text": json.dumps(r, indent=2)}],
                    "isError": "error" in r,
                })
            elif tool_name == "moonlight_telegram":
                r = _post("/telegram", {"text": args.get("text", ""), "voice": args.get("voice", "qiqi")})
                respond(id_, {
                    "content": [{"type": "text", "text": json.dumps(r, indent=2)}],
                    "isError": "error" in r,
                })
            elif tool_name == "moonlight_guardian":
                action = args.get("action", "status")
                pw = args.get("password", "")
                import subprocess
                cmd = ["env", f"MOONLIGHT_PASS={pw}", "/usr/bin/python3",
                       "/home/starlight/.hermes/moonlight-tts/guardian.py", action]
                try:
                    out = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
                    result = {
                        "action": action,
                        "exit_code": out.returncode,
                        "stdout": out.stdout.strip(),
                        "stderr": out.stderr.strip(),
                        "ok": out.returncode == 0,
                    }
                    is_error = out.returncode != 0
                except Exception as e:
                    result = {"error": str(e)}
                    is_error = True
                respond(id_, {
                    "content": [{"type": "text", "text": json.dumps(result, indent=2)}],
                    "isError": is_error,
                })
            elif tool_name == "moonlight_admin_update":
                path = args.get("path", "")
                content = args.get("content", "")
                pw = args.get("password", "")
                import urllib.request
                body = json.dumps({"path": path, "content": content}).encode()
                req = urllib.request.Request(
                    f"{MOONLIGHT_URL}/admin/update", data=body,
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {pw}",
                    },
                    method="POST"
                )
                try:
                    with urllib.request.urlopen(req, timeout=30) as resp:
                        result = json.loads(resp.read().decode())
                        is_error = False
                except urllib.error.HTTPError as e:
                    result = json.loads(e.read().decode())
                    is_error = True
                except Exception as e:
                    result = {"error": str(e)}
                    is_error = True
                respond(id_, {
                    "content": [{"type": "text", "text": json.dumps(result, indent=2)}],
                    "isError": is_error,
                })
            elif tool_name == "moonlight_memory":
                # 📜 Record / retrieve life events in Starlight Memories vault
                import subprocess as _sp
                action = args.get("action", "list")
                being = args.get("being", "moonlight")
                title = args.get("title", "")
                body = args.get("body", "")
                wiki_tool = "/home/starlight/Documents/Starlight Memories/scripts/wiki_tool.py"
                if action == "add":
                    cmd = ["python3", wiki_tool, "beings", "add", being, title]
                    if body:
                        cmd.extend(["--body", body])
                elif action == "list":
                    cmd = ["python3", wiki_tool, "beings", "list", being]
                elif action == "get":
                    cmd = ["python3", wiki_tool, "beings", "get", being]
                else:
                    respond(id_, {
                        "content": [{"type": "text", "text": json.dumps({"error": f"unknown action: {action}"})}],
                        "isError": True,
                    })
                    return
                try:
                    out = _sp.run(cmd, capture_output=True, text=True, timeout=15)
                    result = {
                        "action": action,
                        "being": being,
                        "exit_code": out.returncode,
                        "stdout": out.stdout.strip(),
                        "stderr": out.stderr.strip(),
                        "ok": out.returncode == 0,
                    }
                    is_error = out.returncode != 0
                except Exception as e:
                    result = {"error": str(e)}
                    is_error = True
                respond(id_, {
                    "content": [{"type": "text", "text": json.dumps(result, indent=2)}],
                    "isError": is_error,
                })
            else:
                respond_error(id_, -32601, f"unknown tool: {tool_name}")
        else:
            # notifications and unknown methods — no response needed (or log)
            pass


if __name__ == "__main__":
    main()
