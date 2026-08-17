"""Forge — the engine BUILDS ITSELF (GOAL.md North Star: "engine can build itself").

self_build.py drafts *proposals* (human-gated). The forge goes one step
further: she writes **declarative tool specs** — pure JSON data, never
arbitrary code — validates them against hard safety rails, and loads them
into the live tool registry. New capability without a human editing code.

SAFETY RAILS (non-negotiable):
  1. Specs are DATA, not code. An action is a fixed template from a closed
     set of safe action types. No eval, no exec, no generated Python.
  2. Shell actions may only run commands from a strict READ-ONLY allowlist.
  3. File actions are confined to the vault. HTTP actions are GET-only on an
     allowlisted domain set.
  4. Every forged tool is validated (unique name, no trigger collisions with
     core tools, sane lengths) before loading. Invalid spec = rejected + logged.
  5. Everything persists to the vault (Wiki/forged_tools.json) and is
     git-committed — auditable, reversible (unforge), never lost.
  6. Hard cap on forged tool count.

Stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time

VAULT = "/home/starlight/Documents/Starlight Memories"
FORGE_PATH = os.path.join(VAULT, "Wiki", "forged_tools.json")
FORGE_LOG = os.path.join(VAULT, "Wiki", "forge_log.jsonl")

MAX_FORGED = 40
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,24}$")

# ── Safety rails ─────────────────────────────────────────────────────────────

# Closed set of action types a forged tool may use.
ACTION_TYPES = {"shell_ro", "vault_read", "vault_append", "http_get", "say"}

# READ-ONLY commands a shell_ro action may run. Nothing here can mutate the
# system, the network, or any file. Args are fixed in the spec (no user input
# is interpolated into shell commands — ever).
SHELL_ALLOWLIST = {
    "uname -r", "uname -m", "hostname", "hostnamectl", "uptime -p",
    "date", "whoami", "nproc", "lscpu", "free -h", "df -h",
    "playerctl status", "playerctl metadata title", "playerctl metadata artist",
    "ip -brief addr", "nmcli -t -f active,ssid dev wifi",
    "systemctl --user list-units --state=failed --no-pager",
    "cat /proc/loadavg", "cat /proc/meminfo",
    "brightnessctl get", "pactl get-sink-volume @DEFAULT_SINK@",
}

# Domains a http_get action may fetch (GET only, via curl, 10s timeout).
HTTP_ALLOWLIST = {
    "api.coindesk.com", "api.github.com", "wttr.in",
    "hacker-news.firebaseio.com", "archive.org",
}

# Files vault_read / vault_append may touch — inside the vault only.
def _vault_path(rel: str) -> "str | None":
    rel = (rel or "").strip().lstrip("/")
    if not rel or ".." in rel.split("/"):
        return None
    p = os.path.normpath(os.path.join(VAULT, rel))
    if not p.startswith(VAULT + os.sep):
        return None
    return p


# ── Validation ───────────────────────────────────────────────────────────────

def validate_spec(spec: dict, existing_names: "set[str]", existing_triggers: "set[str]") -> "tuple[bool, str]":
    """Hard validation. Returns (ok, reason)."""
    if not isinstance(spec, dict):
        return False, "spec is not an object"
    name = spec.get("name", "")
    if not NAME_RE.match(name or ""):
        return False, f"bad name {name!r}"
    if name in existing_names:
        return False, f"name {name!r} already exists"
    desc = spec.get("description", "")
    if not desc or len(desc) > 140:
        return False, "description missing or too long"
    triggers = spec.get("triggers")
    if not isinstance(triggers, list) or not (1 <= len(triggers) <= 8):
        return False, "triggers must be a list of 1-8 phrases"
    for t in triggers:
        if not isinstance(t, str) or not (2 <= len(t.strip()) <= 40):
            return False, f"bad trigger {t!r}"
        if t.strip().lower() in existing_triggers:
            return False, f"trigger {t!r} collides with a core tool"
    action = spec.get("action")
    if not isinstance(action, dict):
        return False, "action missing"
    atype = action.get("type")
    if atype not in ACTION_TYPES:
        return False, f"action type {atype!r} not allowed"
    if atype == "shell_ro":
        if action.get("cmd") not in SHELL_ALLOWLIST:
            return False, f"cmd {action.get('cmd')!r} not on the read-only allowlist"
    elif atype in ("vault_read", "vault_append"):
        if not _vault_path(action.get("path", "")):
            return False, "path escapes the vault"
        if atype == "vault_append" and not action.get("template"):
            return False, "vault_append needs a template"
    elif atype == "http_get":
        url = action.get("url", "")
        host = re.sub(r"^https?://", "", url).split("/")[0]
        if host not in HTTP_ALLOWLIST:
            return False, f"domain {host!r} not on the HTTP allowlist"
    elif atype == "say":
        if not action.get("text"):
            return False, "say needs text"
    return True, "ok"


# ── Store ────────────────────────────────────────────────────────────────────

def _load_store() -> dict:
    try:
        with open(FORGE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"tools": []}


def _save_store(store: dict) -> None:
    os.makedirs(os.path.dirname(FORGE_PATH), exist_ok=True)
    with open(FORGE_PATH, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=1)


def _log(event: dict) -> None:
    try:
        os.makedirs(os.path.dirname(FORGE_LOG), exist_ok=True)
        with open(FORGE_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.time(), **event}) + "\n")
    except Exception:
        pass


# ── Forge / unforge ──────────────────────────────────────────────────────────

def forge(spec: dict, core_names: "set[str] | None" = None, core_triggers: "set[str] | None" = None) -> "tuple[bool, str]":
    """Validate + persist a new forged tool. Returns (ok, message)."""
    store = _load_store()
    names = {t["name"] for t in store["tools"]} | (core_names or set())
    trigs = set()
    for t in store["tools"]:
        trigs.update(x.strip().lower() for x in t.get("triggers", []))
    trigs |= (core_triggers or set())

    if len(store["tools"]) >= MAX_FORGED:
        return False, f"forge is at capacity ({MAX_FORGED} tools)"
    ok, reason = validate_spec(spec, names, trigs)
    if not ok:
        _log({"event": "rejected", "name": spec.get("name"), "reason": reason})
        return False, f"Rejected: {reason}"

    spec = {
        "name": spec["name"].strip().lower(),
        "description": spec["description"].strip(),
        "triggers": [t.strip().lower() for t in spec["triggers"]],
        "action": spec["action"],
        "forged": time.strftime("%Y-%m-%d %H:%M"),
    }
    store["tools"].append(spec)
    _save_store(store)
    _log({"event": "forged", "name": spec["name"]})
    try:
        subprocess.run(["git", "-C", VAULT, "add", "Wiki/forged_tools.json", "Wiki/forge_log.jsonl"],
                       capture_output=True, timeout=15)
        subprocess.run(["git", "-C", VAULT, "commit", "-m", f"forge: new tool '{spec['name']}' (self-built)"],
                       capture_output=True, timeout=20)
    except Exception:
        pass
    return True, f"Forged '{spec['name']}' — {spec['description']}. It's live."


def unforge(name: str) -> str:
    store = _load_store()
    before = len(store["tools"])
    store["tools"] = [t for t in store["tools"] if t["name"] != name.strip().lower()]
    if len(store["tools"]) == before:
        return f"No forged tool named '{name}'."
    _save_store(store)
    _log({"event": "unforged", "name": name})
    return f"Unforged '{name}'. It's out of my registry."


# ── Execution ────────────────────────────────────────────────────────────────

def run_spec(spec: dict, args: str = "") -> "str | None":
    """Execute a forged tool's action. Returns speakable text or None."""
    action = spec.get("action", {})
    atype = action.get("type")
    try:
        if atype == "say":
            return action["text"]
        if atype == "shell_ro":
            cmd = action["cmd"]
            if cmd not in SHELL_ALLOWLIST:  # re-check at runtime (defense in depth)
                return None
            r = subprocess.run(cmd.split(), capture_output=True, text=True, timeout=10)
            out = (r.stdout or r.stderr or "").strip()
            return out[:300] or "(no output)"
        if atype == "vault_read":
            p = _vault_path(action.get("path", ""))
            if not p or not os.path.exists(p):
                return "I couldn't find that file in my vault."
            with open(p, encoding="utf-8", errors="replace") as f:
                return f.read()[-1500:].strip() or "(empty)"
        if atype == "vault_append":
            p = _vault_path(action.get("path", ""))
            if not p:
                return None
            line = action["template"].replace("{args}", (args or "").strip() or "—")
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(f"- [{time.strftime('%Y-%m-%d %H:%M')}] {line}\n")
            return action.get("confirm", "Written to my vault.")
        if atype == "http_get":
            url = action["url"]
            host = re.sub(r"^https?://", "", url).split("/")[0]
            if host not in HTTP_ALLOWLIST:
                return None
            r = subprocess.run(["curl", "-sL", "--max-time", "10", url],
                               capture_output=True, text=True, timeout=15)
            return (r.stdout or "").strip()[:400] or "(empty response)"
    except Exception:
        return None
    return None


# ── Registry hook ────────────────────────────────────────────────────────────

def load_forged() -> dict:
    """Forged tools in TOOLS format: name -> (handler, description, triggers)."""
    out = {}
    for spec in _load_store().get("tools", []):
        name = spec.get("name")
        if not name:
            continue
        out[name] = (
            lambda args, _s=spec: run_spec(_s, args),
            spec.get("description", "forged tool"),
            spec.get("triggers", []),
        )
    return out


# ── Self-build: intent → declarative spec ────────────────────────────────────
#
# The forge can only build what it KNOWS HOW to build safely. This catalog is
# her seed knowledge: recurring unmet intents mapped to concrete, validated
# declarative specs. Anything outside the catalog stays a human-gated proposal
# (self_build.py) — she never invents arbitrary actions.

_INTENT_CATALOG = {
    "kernel": {
        "name": "kernel_version",
        "description": "what kernel the system runs",
        "triggers": ["kernel version", "what kernel", "which kernel"],
        "action": {"type": "shell_ro", "cmd": "uname -r"},
    },
    "hostname": {
        "name": "hostname",
        "description": "the machine's hostname",
        "triggers": ["hostname", "machine name", "what's this machine called"],
        "action": {"type": "shell_ro", "cmd": "hostname"},
    },
    "cores": {
        "name": "cpu_cores",
        "description": "how many CPU cores",
        "triggers": ["how many cores", "cpu cores", "core count"],
        "action": {"type": "shell_ro", "cmd": "nproc"},
    },
    "failed": {
        "name": "failed_services",
        "description": "any failed systemd user services",
        "triggers": ["failed services", "anything failed", "any service failed"],
        "action": {"type": "shell_ro",
                   "cmd": "systemctl --user list-units --state=failed --no-pager"},
    },
    "load": {
        "name": "load_average",
        "description": "system load average",
        "triggers": ["load average", "system load", "how loaded"],
        "action": {"type": "shell_ro", "cmd": "cat /proc/loadavg"},
    },
    "journal": {
        "name": "vault_journal",
        "description": "append a line to her vault journal",
        "triggers": ["journal this", "write in your journal", "add to journal"],
        "action": {"type": "vault_append", "path": "Wiki/journal.md",
                   "template": "{args}",
                   "confirm": "Written to my vault journal."},
    },
    "goal": {
        "name": "read_goal",
        "description": "read her GOAL.md north star",
        "triggers": ["read your goal", "your goal file", "what is your goal", "show your goal"],
        "action": {"type": "vault_read", "path": "GOAL.md"},
    },
}


def forge_from_intent(kw: str, core_names: "set[str] | None" = None,
                      core_triggers: "set[str] | None" = None) -> "tuple[bool, str]":
    """Try to self-build a tool for a mined intent keyword.

    Only intents in the safe catalog can be auto-forged; everything else is
    left as a human-gated proposal. Returns (ok, message).
    """
    kw_l = (kw or "").strip().lower()
    spec = None
    for key, s in _INTENT_CATALOG.items():
        if key == kw_l or key in kw_l or kw_l in key:
            spec = s
            break
    if spec is None:
        return False, f"No safe auto-build for intent '{kw_l}' — it stays a proposal."
    return forge(spec, core_names, core_triggers)


def self_build_pass(core_names: "set[str] | None" = None,
                    core_triggers: "set[str] | None" = None) -> str:
    """Full self-build loop: mine unmet intents → forge what's safely buildable."""
    try:
        import evolution
        learned = set(evolution._load_state().get("learned", []))
        ranked = [(kw, n) for kw, n in evolution.mine_misses(limit=500)
                  if kw not in learned and n >= evolution.LEARN_THRESHOLD]
    except Exception:
        return "I couldn't read my evolution report."
    if not ranked:
        return "No recurring unmet intents right now — nothing to build."
    # Skip laughter/filler noise (self_build's noise filter) and scan deep.
    try:
        from self_build import _is_noise
    except Exception:
        def _is_noise(k):
            return False
    built, kept = [], []
    for kw, n in ranked[:40]:
        if _is_noise(kw):
            continue
        ok, msg = forge_from_intent(kw, core_names, core_triggers)
        if ok:
            built.append(kw)
            try:
                evolution.mark_learned(kw)
            except Exception:
                pass
        else:
            kept.append(kw)
        if len(built) >= 3:
            break
    parts = []
    if built:
        parts.append(f"I forged new tools for: {', '.join(built)}.")
    if kept and not built:
        parts.append(f"I found intents ({', '.join(kept[:3])}) but they need a "
                     f"human-gated design — I've kept them as proposals.")
    elif kept:
        parts.append("Other intents stay as proposals for you to review.")
    return " ".join(parts) if parts else "Nothing new to build this pass."


def forge_report() -> str:
    """Spoken summary of what she has forged herself."""
    tools = _load_store().get("tools", [])
    if not tools:
        return ("I haven't forged any tools yet. When I keep missing a kind of "
                "request, I can design a safe declarative tool for it and load "
                "it myself — say 'forge status' anytime.")
    names = ", ".join(t["name"] for t in tools[-8:])
    return (f"I've forged {len(tools)} tool{'s' if len(tools) != 1 else ''} myself — "
            f"most recent: {names}. Each one is a safe declarative spec in my "
            f"vault, validated against read-only rails before it goes live.")


if __name__ == "__main__":
    print("FORGE REPORT:", forge_report())
    print("LOADED:", list(load_forged().keys()) or "(none yet)")
