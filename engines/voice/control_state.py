"""Small owner-only state files shared by the voice service and local clients."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import tempfile


def directory() -> Path:
    root = Path(os.environ.get("XDG_STATE_HOME", ""))
    return (root if root.is_absolute() else Path.home() / ".local/state") / "starlight"


def load(path: Path) -> dict:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 16384:
            raise ValueError("Unsafe control state")
        data = json.loads(f.read(16385))
    if not isinstance(data, dict) or not data:
        raise ValueError("Invalid control state")
    return data


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    parent = path.parent.lstat()
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid()
            or parent.st_mode & 0o022 or path.is_symlink()):
        raise OSError("Unsafe control state directory or file")
    fd, name = tempfile.mkstemp(prefix="." + path.name + "-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        dfd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        Path(name).unlink(missing_ok=True)


def locked_on_disk():
    """Local desktop helpers can also run outside the coordinator process."""
    try:
        lock = load(directory() / "wake_lock.json")
        return bool(lock) and lock.get("locked") is not False
    except (OSError, ValueError):
        return True


def playback_blocked():
    """Read by the separate GSV process, including for unsolicited briefings."""
    try:
        root = directory()
        if locked_on_disk():
            return True
        power = load(root / "power_mode.json")
        return bool(power and power["components"]["tts"] is not True)
    except (OSError, ValueError, KeyError, TypeError):
        return True
