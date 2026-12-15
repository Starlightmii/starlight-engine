"""Bounded, owner-owned JSON preferences with atomic and serialized writes.

No credentials are accepted or printed here. Existing owner-owned 0644
preference files remain readable; every successful write produces mode 0600.
"""
from __future__ import annotations

import copy
import fcntl
import json
import os
from pathlib import Path
import secrets
import stat
import threading

MAX_BYTES = 65536
_LOCK = threading.RLock()


class StorageError(OSError):
    """A failed preference operation; committed means inspect before retry."""
    def __init__(self, message, *, committed=False):
        super().__init__(message)
        self.committed = bool(committed)


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _check(info, *, private=False):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or (private and info.st_mode & 0o077)):
        raise StorageError("Preferences require a regular owner-owned file")
    if info.st_size > MAX_BYTES:
        raise StorageError("Preference file exceeds the size limit")


def _read(path, *, dir_fd=None):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     dir_fd=dir_fd)
    except FileNotFoundError:
        return {}, None
    except OSError as exc:
        raise StorageError("Could not open preference file safely") from exc
    try:
        info = os.fstat(fd)
        _check(info)
        chunks, total = [], 0
        while total <= MAX_BYTES:
            chunk = os.read(fd, min(8192, MAX_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > MAX_BYTES:
            raise StorageError("Preference file exceeds the size limit")
        if _identity(os.fstat(fd)) != _identity(info):
            raise StorageError("Preference file changed while reading")
        raw = b"".join(chunks)
    finally:
        os.close(fd)
    try:
        value = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise StorageError("Preference file is not valid JSON") from exc
    if type(value) is not dict:
        raise StorageError("Preference file must contain a JSON object")
    return value, _identity(info)


def read_json(path):
    """Return one coherent file snapshot. Only a missing file means empty."""
    return _read(Path(path))[0]


def update_json(path, transform):
    """Apply transform(current_dict) under a file lock and atomic replacement.

    A failed write leaves the prior file intact unless .committed is True.
    Noncooperating file replacement during this operation is detected.
    """
    path = Path(path)
    with _LOCK:
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY
                             | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError as exc:
            raise StorageError("Could not prepare preference directory") from exc
        lock = None
        temporary = None
        committed = False
        try:
            parent_info = os.fstat(parent)
            if parent_info.st_uid != os.getuid():
                raise StorageError("Preference directory must belong to the current owner")
            lock = os.open("." + path.name + ".lock", os.O_CREAT | os.O_RDWR
                           | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=parent)
            _check(os.fstat(lock), private=True)
            fcntl.flock(lock, fcntl.LOCK_EX)
            current, before = _read(path.name, dir_fd=parent)
            result = transform(copy.deepcopy(current))
            if type(result) is not dict:
                raise ValueError("Preference update must produce a JSON object")
            payload = (json.dumps(result, ensure_ascii=False, sort_keys=True,
                                  indent=2, allow_nan=False) + "\n").encode("utf-8")
            if len(payload) > MAX_BYTES:
                raise ValueError("Preference update exceeds the size limit")
            temporary = "." + path.name + "." + secrets.token_hex(12) + ".tmp"
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=parent)
            with os.fdopen(fd, "wb") as output:
                os.fchmod(output.fileno(), 0o600)
                output.write(payload)
                output.flush()
                os.fsync(output.fileno())
            try:
                latest = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                _check(latest)
                after = _identity(latest)
            except FileNotFoundError:
                after = None
            if after != before:
                raise StorageError("Preference file changed before commit")
            actual_parent = os.stat(path.parent, follow_symlinks=False)
            if (actual_parent.st_dev, actual_parent.st_ino) != (
                    parent_info.st_dev, parent_info.st_ino):
                raise StorageError("Preference directory changed before commit")
            os.replace(temporary, path.name, src_dir_fd=parent, dst_dir_fd=parent)
            committed = True
            os.fsync(parent)
            return copy.deepcopy(result)
        except OSError as exc:
            if isinstance(exc, StorageError) and not committed:
                raise
            raise StorageError(
                "Preferences were committed but durability is unconfirmed; inspect before retrying"
                if committed else "Could not persist preferences",
                committed=committed) from exc
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary, dir_fd=parent)
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
            if lock is not None:
                os.close(lock)
            os.close(parent)
