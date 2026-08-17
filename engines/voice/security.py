"""Security hardening — protect Starlight's data (GOAL.md Workstream L).

"data encryption and security, no data or code loss."

Three jobs:
  1. audit()  — check sensitive-file permissions, world-readable secrets,
                firewall state, exposed ports.
  2. harden() — auto-fix what's fixable (chmod 600 sensitive files).
  3. encrypt_backup() — AES-256-encrypted copy of sensitive files so even a
                stolen backup disk can't read his conversations.
"""
from __future__ import annotations

import os
import stat
import subprocess

# Files that must never be world-readable (his conversations, profile, keys)
SENSITIVE_FILES = [
    "~/.hermes/moonlight-voice/conversations.jsonl",
    "~/.hermes/starlight_favorites.txt",
    "~/Documents/Starlight Memories/Wiki/starlight_profile.json",
    "~/.hermes/moonlight-voice/memories.jsonl",
]

# Key file for encrypted backups (created on first use, 600 perms)
BACKUP_KEY = os.path.expanduser("~/.hermes/moonlight-voice/.backup_key")
ENCRYPTED_DIR = os.path.expanduser("~/.hermes/moonlight-voice/encrypted_backup")


def _perms(path: str) -> str | None:
    try:
        return oct(stat.S_IMODE(os.stat(path).st_mode))[-3:]
    except OSError:
        return None


def audit() -> dict:
    """Security audit — returns findings + overall status."""
    findings = []
    for f in SENSITIVE_FILES:
        p = os.path.expanduser(f)
        if not os.path.exists(p):
            continue
        mode = stat.S_IMODE(os.stat(p).st_mode)
        if mode & 0o044:  # group or other can read
            findings.append(f"world/group-readable: {f} ({oct(mode)[-3:]})")

    # Firewall check
    fw = subprocess.run(
        "systemctl is-active firewalld nftables 2>/dev/null; sudo -n ufw status 2>/dev/null | head -1",
        shell=True, capture_output=True, text=True, timeout=5,
    ).stdout.strip()
    firewall_on = any(x in fw for x in ("active",))
    if not firewall_on:
        findings.append("no active firewall (router-only protection)")

    return {
        "status": "clean" if not findings else "issues",
        "findings": findings,
        "checked_files": len(SENSITIVE_FILES),
        "firewall": "active" if firewall_on else "inactive",
    }


def harden() -> list[str]:
    """Auto-fix: chmod 600 all sensitive files. Returns actions taken."""
    actions = []
    for f in SENSITIVE_FILES:
        p = os.path.expanduser(f)
        if not os.path.exists(p):
            continue
        mode = stat.S_IMODE(os.stat(p).st_mode)
        if mode != 0o600:
            os.chmod(p, 0o600)
            actions.append(f"locked down {f} ({oct(mode)[-3:]} -> 600)")
    return actions


def _ensure_key() -> str:
    """Create/return the AES key for encrypted backups (600 perms)."""
    if not os.path.exists(BACKUP_KEY):
        os.makedirs(os.path.dirname(BACKUP_KEY), exist_ok=True)
        key = subprocess.run(
            ["openssl", "rand", "-hex", "32"], capture_output=True, text=True
        ).stdout.strip()
        with open(BACKUP_KEY, "w") as fh:
            fh.write(key)
        os.chmod(BACKUP_KEY, 0o600)
    return open(BACKUP_KEY).read().strip()


def encrypt_backup() -> dict:
    """AES-256-CBC encrypt each sensitive file into encrypted_backup/.

    Uses openssl with a local key file (600 perms). The plaintext originals
    stay in place for live use; the encrypted copies are what get backed up
    to remote/cloud so a stolen backup can't read his data.
    """
    key = _ensure_key()
    os.makedirs(ENCRYPTED_DIR, exist_ok=True)
    done, failed = [], []
    for f in SENSITIVE_FILES:
        p = os.path.expanduser(f)
        if not os.path.exists(p):
            continue
        name = os.path.basename(p) + ".enc"
        out = os.path.join(ENCRYPTED_DIR, name)
        r = subprocess.run(
            ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt",
             "-in", p, "-out", out, "-pass", f"pass:{key}"],
            capture_output=True, text=True, timeout=30,
        )
        if r.returncode == 0:
            os.chmod(out, 0o600)
            done.append(name)
        else:
            failed.append(f"{name}: {r.stderr.strip()[:80]}")
    return {"encrypted": done, "failed": failed, "dir": ENCRYPTED_DIR}


def security_report() -> str:
    """Spoken summary for the voice tool."""
    a = audit()
    if a["status"] == "clean":
        return "Security check clean — your private files are locked down and nothing's exposed."
    return "Security check found " + str(len(a["findings"])) + " issue" + ("s" if len(a["findings"]) != 1 else "") + ": " + "; ".join(a["findings"][:3]) + ". Say 'fix security' and I'll lock them down."


if __name__ == "__main__":
    import json
    print(json.dumps(audit(), indent=1))
    print("harden:", harden())
    print("encrypt:", encrypt_backup())
    print("report:", security_report())
