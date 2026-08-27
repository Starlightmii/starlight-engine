"""Control layer for Starlight OS — every action is REAL.

Nothing here is cosmetic. Each function performs the actual operation
and returns (ok: bool, message: str) so the UI can report truth.

  toggle(key, value)   -> POST :8771/toggles  (hot-writes master.yaml)
  set_provider(k, v)   -> POST :8771/toggles  (providers.llm / providers.tts)
  unit(action, name)   -> systemctl --user <start|stop|restart> <name>
  fire_turn(persona)   -> POST :8771/turn     (synthetic wake, no mic)
  set_persona(name)    -> persists to ~/.hermes/starlight/moon_persona
"""
import json
import os
import subprocess
import urllib.request

ENGINE = "http://127.0.0.1:8771"
PERSONA_FILE = os.path.expanduser("~/.hermes/starlight/moon_persona")

# toggles the OS exposes, with human labels + description
TOGGLE_DEFS = [
    ("barge_in", "barge-in", "interrupt her while she speaks"),
    ("semantic_vad", "semantic vad", "end turn on meaning, not silence"),
    ("auto_ack_backchannel", "auto ack", "soft 'mhm' while you talk"),
    ("gpu_juggler", "gpu juggler", "auto-swap models to fit VRAM"),
]

# LLM provider choices (providers.llm)
LLM_MODES = ["cloud_omni", "local", "both"]
# TTS provider choices (providers.tts)
TTS_MODES = ["gpt_sovits_opt", "kokoro_base"]


def _post(url, payload, timeout=3.0):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception as e:
        return {"error": str(e)}


def toggle(key, value):
    """Flip a master.yaml toggle. Returns (ok, msg)."""
    r = _post(f"{ENGINE}/toggles", {"key": key, "value": bool(value)})
    if r.get("ok"):
        return True, f"{key} → {'on' if value else 'off'}"
    return False, r.get("error", "toggle failed")


def set_provider(sub, value):
    """Switch providers.llm or providers.tts. Returns (ok, msg)."""
    r = _post(f"{ENGINE}/toggles", {"key": f"providers.{sub}", "value": value})
    if r.get("ok"):
        return True, f"{sub} → {value}"
    return False, r.get("error", "provider switch failed")


def unit(action, name):
    """systemctl --user <action> <name>.service. Returns (ok, msg)."""
    if action not in ("start", "stop", "restart"):
        return False, f"bad action {action}"
    if not name.endswith(".service"):
        name += ".service"
    try:
        r = subprocess.run(["systemctl", "--user", action, name],
                           capture_output=True, text=True, timeout=20)
        if r.returncode == 0:
            return True, f"{name} {action}ed"
        return False, (r.stderr or r.stdout or "failed").strip()[:80]
    except Exception as e:
        return False, str(e)[:80]


def fire_turn(persona="moonlight", text="hello"):
    """POST /turn — synthetic wake through the full pipeline. (ok, msg)."""
    r = _post(f"{ENGINE}/turn", {"persona": persona, "text": text}, timeout=8.0)
    if r.get("error"):
        return False, r["error"][:80]
    return True, f"turn fired ({persona})"


def set_persona(name):
    """Persist the active persona. Returns (ok, msg)."""
    name = str(name).lower()
    if name not in ("moonlight", "zero_two"):
        return False, f"unknown persona {name}"
    try:
        os.makedirs(os.path.dirname(PERSONA_FILE), exist_ok=True)
        with open(PERSONA_FILE, "w") as f:
            f.write(name)
        return True, f"persona → {name}"
    except Exception as e:
        return False, str(e)[:80]


def load_persona(default="moonlight"):
    try:
        with open(PERSONA_FILE) as f:
            return f.read().strip() or default
    except Exception:
        return default
