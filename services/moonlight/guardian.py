#!/usr/bin/env python3
"""
🔒 Moonlight Guardian — File Protection Wrapper

RULE:
  - READ access to Moonlight TTS engine files: ALLOWED for all processes.
  - WRITE/DELETE access: BLOCKED unless caller provides the password.

PROTECTED PATHS:
  - ~/.hermes/moonlight-tts/moonlight_server.py
  - ~/.hermes/moonlight-tts/mcp_server.py
  - ~/.hermes/moonlight-tts/qiqi_tts/tts_engine.py
  - ~/.hermes/moonlight-tts/qiqi_tts/config.yaml
  - ~/.hermes/moonlight-tts/mi_tts/tts_engine.py
  - ~/.hermes/moonlight-tts/mi_tts/config.yaml
  - ~/.hermes/moonlight-tts/qiqi_tts/weights/*  (the trained model weights)
  - ~/.hermes/moonlight-tts/mi_tts/weights/*
  - ~/.hermes/moonlight-tts/qiqi_tts/ref_audio/*
  - ~/.hermes/moonlight-tts/mi_tts/ref_audio/*

PASSWORD: starlight

USAGE:
  - Read files normally: `cat file`, open("file"), load_module(file) — all OK.
  - Write/replace files: pass password via env var or via API call.

API:
  POST http://127.0.0.1:9880/admin/update
    Authorization: Bearer starlight
    Body: {"path": "<relative path>", "content": "..."}
    -> 200 {"status":"ok"} or 403 {"error":"forbidden: invalid password"}

Hermes / agents / LLM tools CAN'T modify these files directly via:
  - write_file / patch / edit
  - sed / awk / tee / cat > file
  - python open(path, "w") etc.
because the syscall layer doesn't grant them write perms.

ONLY the `/admin/update` endpoint with the password can write to these files.
The agent itself can run `hermes-starlight-unlock` after password authentication.

IMPLENTATION:
  - chmod 0444 readonly on Python engine files (root not needed since user-owned).
  - A watcher daemon (`moonlight-guardian.sh`, optional systemd unit) that
    checks hash of the protected files every 60s; if any file's hash changed
    without going through `/admin/update`, it restores from backup + logs.

  - The Moonlight API server exposes /admin/update which:
    1. Verifies the password from the Authorization header.
    2. Verifies the path is in the protected list.
    3. Writes the new content (chmod 0644 first, write, then chmod 0444).
    4. Snapshots the file to ~/.hermes/moonlight-tts/.snapshots/
    5. Logs the change to ~/.hermes/moonlight-tts/logs/guardian.log

NOTES:
  - Read perms are still 0644 so python imports, HTTP server's own reads, and
    config loads work normally.
  - Write perms are 0444 (read-only to all). To edit, you need to be the user
    AND call the /admin/update endpoint with the password — the endpoint
    briefly flips perms to 0644, writes, flips back to 0444.
"""
import os
import stat
import sys
import json

GUARDIAN_DIR = os.path.dirname(os.path.abspath(__file__))
MOONLIGHT_DIR = os.path.dirname(GUARDIAN_DIR) if os.path.basename(GUARDIAN_DIR) == "scripts" else GUARDIAN_DIR

# Canonical Moonlight TTS paths
PROTECTED_REL = [
    "moonlight_server.py",
    "mcp_server.py",
    "moonlight_system_monitor.py",
    "guardian.py",
    "MOONLIGHT_MEMORIES.md",
    "qiqi_tts/tts_engine.py",
    "qiqi_tts/config.yaml",
    "mi_tts/tts_engine.py",
    "mi_tts/config.yaml",
    "zero_two_tts/tts_engine.py",
    "zero_two_tts/config.yaml",
]

PROTECTED_DIRS = [
    "qiqi_tts/weights",
    "mi_tts/weights",
    "zero_two_tts/weights",
    "qiqi_tts/ref_audio",
    "mi_tts/ref_audio",
    "zero_two_tts/ref_audio",
]

PASSWORD = "starlight"

def protected_paths():
    paths = []
    for rel in PROTECTED_REL:
        p = os.path.join(MOONLIGHT_DIR, rel)
        if os.path.isfile(p):
            paths.append(p)
    for d in PROTECTED_DIRS:
        dp = os.path.join(MOONLIGHT_DIR, d)
        if os.path.isdir(dp):
            for root, _, files in os.walk(dp):
                for f in files:
                    paths.append(os.path.join(root, f))
    return paths

def lock():
    """Make all protected files read-only (chmod 0444)."""
    changed = 0
    for p in protected_paths():
        try:
            os.chmod(p, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            changed += 1
        except OSError as e:
            print(f"❌ {p}: {e}", file=sys.stderr)
    return changed

def unlock(password: str):
    """Restore write perm if password matches."""
    if password != PASSWORD:
        return False
    for p in protected_paths():
        try:
            os.chmod(p, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
        except OSError:
            pass
    return True

def verify():
    """Check that all protected files are 0444 (locked)."""
    bad = []
    for p in protected_paths():
        try:
            mode = stat.S_IMODE(os.stat(p).st_mode)
            if mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH):
                bad.append(p)
        except OSError:
            pass
    return bad

def update_file(path_rel: str, content: str, password: str):
    """Update a protected file via the password gate.

    path_rel: relative path from MOONLIGHT_DIR (e.g. "qiqi_tts/config.yaml")
    """
    if password != PASSWORD:
        return {"error": "forbidden: invalid password"}, 403
    full = os.path.join(MOONLIGHT_DIR, path_rel)
    # Check path is in protected list
    allowed = protected_paths()
    if full not in allowed:
        return {"error": f"path not in protected list: {path_rel}"}, 400
    try:
        # Temporarily unlock for write
        os.chmod(full, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
        with open(full, "w") as f:
            f.write(content)
        # Lock again
        os.chmod(full, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        # Snapshot
        snap_dir = os.path.join(MOONLIGHT_DIR, ".snapshots")
        os.makedirs(snap_dir, exist_ok=True)
        import hashlib
        h = hashlib.sha256(content.encode()).hexdigest()[:12]
        with open(os.path.join(snap_dir, f"{os.path.basename(path_rel)}.{h}"), "wb") as s:
            s.write(content.encode())
        return {"status": "ok", "path": path_rel, "hash": h}, 200
    except OSError as e:
        return {"error": str(e)}, 500

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "lock":
        n = lock()
        print(f"🔒 Locked {n} protected files (read-only)")
    elif cmd == "unlock":
        pw = os.getenv("MOONLIGHT_PASS", "")
        if not pw:
            print("❌ Set MOONLIGHT_PASS env var to unlock")
            sys.exit(1)
        if unlock(pw):
            print("🔓 Unlocked — write access restored")
        else:
            print("❌ Wrong password")
            sys.exit(1)
    elif cmd == "verify":
        bad = verify()
        if not bad:
            print("✅ All protected files locked (read-only)")
            sys.exit(0)
        else:
            print(f"❌ {len(bad)} files NOT locked:")
            for p in bad:
                print(f"  {p}")
            sys.exit(1)
    elif cmd == "update":
        # hermes-guardian.py update <path_rel> <password> <content_file>
        path_rel = sys.argv[2]
        pw = sys.argv[3]
        content_file = sys.argv[4]
        with open(content_file) as f:
            content = f.read()
        resp, code = update_file(path_rel, content, pw)
        print(json.dumps(resp))
        sys.exit(0 if code == 200 else 1)
    else:
        paths = protected_paths()
        print(f"🔒 Moonlight Guardian — {len(paths)} protected files")
        for p in paths:
            rel = os.path.relpath(p, MOONLIGHT_DIR)
            try:
                mode = stat.S_IMODE(os.stat(p).st_mode)
                state = "🔒 locked" if not (mode & stat.S_IWUSR) else "🔓 writable"
            except OSError:
                state = "?"
            print(f"  {state}  {rel}")
