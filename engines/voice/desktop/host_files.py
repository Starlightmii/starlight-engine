"""Generic host text-file tools for an already authorized local owner.

The caller enforces Full system access. These primitives retain the workspace
file limits and exact-replacement contract while accepting real host paths.
"""
from __future__ import annotations

from contextlib import contextmanager
import errno
import hashlib
import os
from pathlib import Path
import secrets
import stat
import threading

from brain import workspace
from brain.project_session import exchange as _exchange

MAX_FILE = workspace.MAX_FILE
MAX_RESULT = workspace.MAX_RESULT
MAX_ENTRIES = 100
_LOCK = threading.RLock()


class FileConflict(ValueError):
    def __init__(self, message, recovery_path=None):
        super().__init__(message)
        self.recovery_path = recovery_path


class FileOutcomeUncertain(RuntimeError):
    """A file mutation committed before verification or cleanup failed."""
    error_code = "file_outcome_uncertain"
    stage = "post_commit"
    execution_started = True
    execution_uncertain = True
    retry_original = False

    def __init__(self, message, path, recovery_path=None):
        super().__init__(message)
        self.path = str(path)
        self.recovery_path = recovery_path


def _raw_path(name):
    if not isinstance(name, str) or not name or len(name) > 4096 or "\x00" in name:
        raise ValueError("Provide a nonempty host file path of at most 4096 characters")
    value = Path(name).expanduser()
    return value if value.is_absolute() else workspace.root() / value


def path(name, *, missing=False):
    return _raw_path(name).resolve(strict=not missing)


def _encode(text):
    if not isinstance(text, str):
        raise ValueError("File content must be text")
    data = text.encode("utf-8")
    if len(data) > MAX_FILE:
        raise ValueError("File exceeds the 256 KiB text-file limit")
    return data


@contextmanager
def _parent(target, *, create=False):
    if not target.name:
        raise ValueError("Expected a file path")
    if create:
        target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        yield fd
    finally:
        os.close(fd)


def _attributes(fd):
    try:
        return {key: os.getxattr(fd, key) for key in os.listxattr(fd)}
    except OSError as exc:
        if exc.errno in (errno.ENOTSUP, errno.EOPNOTSUPP):
            return {}
        raise


def _attribute_hash(attributes):
    digest = hashlib.sha256()
    for key, value in sorted(attributes.items()):
        encoded = os.fsencode(key)
        digest.update(len(encoded).to_bytes(4, "big") + encoded)
        digest.update(len(value).to_bytes(4, "big") + value)
    return digest.hexdigest()


def _stat_identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_ctime_ns, info.st_mode, info.st_uid, info.st_gid, info.st_nlink)


def _read_at(fd, leaf, *, metadata=False):
    source = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        before = os.fstat(source)
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_FILE:
            raise ValueError("Only regular text files of at most 256 KiB are supported")
        with os.fdopen(os.dup(source), "rb") as stream:
            data = stream.read(MAX_FILE + 1)
        attributes = _attributes(source) if metadata else {}
        after = os.fstat(source)
        if len(data) > MAX_FILE or _stat_identity(before) != _stat_identity(after):
            raise FileConflict("File changed while being read")
        version = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
                   "dev": after.st_dev, "ino": after.st_ino,
                   "mtime_ns": after.st_mtime_ns, "ctime_ns": after.st_ctime_ns,
                   "mode": stat.S_IMODE(after.st_mode), "uid": after.st_uid,
                   "gid": after.st_gid, "links": after.st_nlink,
                   "attributes": _attribute_hash(attributes) if metadata else None}
        return data, version, attributes
    finally:
        os.close(source)


def _same_after_move(left, right):
    # Linux rename may change ctime; content, inode and all copied metadata
    # must still match the observed file.
    return {k: v for k, v in left.items() if k != "ctime_ns"} == {
        k: v for k, v in right.items() if k != "ctime_ns"}


def _check_target(name, target, fd):
    current = target.parent.stat()
    opened = os.fstat(fd)
    if ((current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino)
            or path(name, missing=True) != target):
        raise FileConflict("The target path or its parent directory changed")


def _stage(fd, data, version=None, attributes=None):
    leaf = ".starlight-edit-" + secrets.token_hex(10)
    created = os.open(leaf, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                      0o600, dir_fd=fd)
    try:
        with os.fdopen(created, "wb") as stream:
            stream.write(data)
            stream.flush()
            if version is not None:
                # A temporary file may inherit attributes from its directory.
                # Preserve the source metadata instead of adding new ACLs.
                for key in _attributes(stream.fileno()):
                    if key not in (attributes or {}):
                        os.removexattr(stream.fileno(), key)
                current = os.fstat(stream.fileno())
                if (current.st_uid, current.st_gid) != (version["uid"], version["gid"]):
                    os.fchown(stream.fileno(), version["uid"], version["gid"])
                for key, value in (attributes or {}).items():
                    os.setxattr(stream.fileno(), key, value)
                os.fchmod(stream.fileno(), version["mode"])
            os.fsync(stream.fileno())
        return leaf
    except BaseException:
        try:
            os.unlink(leaf, dir_fd=fd)
        except FileNotFoundError:
            pass
        raise


def read(name):
    target = path(name)
    with _parent(target) as fd:
        data, version, _ = _read_at(fd, target.name)
    text = data.decode("utf-8")
    return {"path": str(target), "content": text[:MAX_RESULT],
            "truncated": len(text) > MAX_RESULT, "bytes": len(data),
            "sha256": version["sha256"], "verified": True}


def write(name, text, expected_sha256=None):
    """Create a new file, or replace a file whose prior hash was read."""
    data = _encode(text)
    if expected_sha256 is not None:
        try:
            result = _replace_file(name, lambda current: text, expected_sha256)
        except FileNotFoundError as exc:
            # A read hash authorizes replacing that version, not recreating a
            # file another writer has since removed.
            raise FileConflict("File no longer exists at the supplied source hash") from exc
        return {**result, "written": result["bytes"] if result["edited"] else 0,
                "replaced": result["edited"]}
    raw = _raw_path(name)
    with _LOCK:
        if os.path.lexists(raw):
            raise ValueError("File already exists; read_file first and retry with its source hash, or use edit_file")
        target = path(name, missing=True)
        with _parent(target, create=True) as fd:
            temporary = _stage(fd, data)
            committed = False
            try:
                _check_target(name, target, fd)
                if os.path.lexists(raw):
                    raise FileConflict("A file appeared at the requested path")
                # link is an atomic create-if-absent; it cannot overwrite a
                # concurrent owner's file between observation and commit.
                try:
                    os.link(temporary, target.name, src_dir_fd=fd, dst_dir_fd=fd,
                            follow_symlinks=False)
                except FileExistsError as exc:
                    # This atomic create failed; it did not replace the target.
                    raise FileConflict("A file appeared at the requested path; current content preserved") from exc
                committed = True
                os.unlink(temporary, dir_fd=fd)
                temporary = None
                os.fsync(fd)
                observed, version, _ = _read_at(fd, target.name)
                _check_target(name, target, fd)
                if observed != data:
                    raise FileConflict("File changed after creation; current content preserved")
            except Exception as exc:
                if committed:
                    raise FileOutcomeUncertain(str(exc), target, getattr(exc, "recovery_path", None)) from exc
                raise
            finally:
                if temporary is not None:
                    try:
                        os.unlink(temporary, dir_fd=fd)
                    except Exception as exc:
                        if committed:
                            raise FileOutcomeUncertain(str(exc), target) from exc
                        raise
    return {"path": str(target), "written": len(observed), "bytes": len(observed),
            "sha256": version["sha256"], "verified": True}


def edit(name, old, new, expected_sha256=None):
    if not isinstance(old, str) or not old or not isinstance(new, str):
        raise ValueError("Provide nonempty old text and replacement text")
    def replacement(text):
        if text.count(old) != 1:
            raise ValueError("Old text must occur exactly once")
        return text.replace(old, new, 1)
    return _replace_file(name, replacement, expected_sha256)


def _replace_file(name, change, expected_sha256=None):
    """Shared version-checked atomic replacement, including empty files."""
    if expected_sha256 is not None and (
            not isinstance(expected_sha256, str) or len(expected_sha256) != 64
            or any(c not in "0123456789abcdef" for c in expected_sha256)):
        raise ValueError("expected_sha256 must be a lowercase SHA-256 digest")
    with _LOCK:
        target = path(name)
        with _parent(target) as fd:
            data, original, attributes = _read_at(fd, target.name, metadata=True)
            if original["links"] != 1:
                raise ValueError("Atomic edit cannot replace a hard-linked file")
            if expected_sha256 is not None and original["sha256"] != expected_sha256:
                raise FileConflict("File no longer matches the supplied source hash")
            text = data.decode("utf-8")
            replacement = _encode(change(text))
            if replacement == data:
                return {"path": str(target), "edited": False, "bytes": len(data),
                        "sha256": original["sha256"], "verified": True}
            temporary = _stage(fd, replacement, original, attributes)
            preserve = False
            committed = False
            try:
                staged = _read_at(fd, temporary, metadata=True)[1]
                _check_target(name, target, fd)
                if _read_at(fd, target.name, metadata=True)[1] != original:
                    raise FileConflict("File changed before edit; current content preserved")
                _exchange(fd, temporary, target.name)
                committed = True
                preserve = True
                try:
                    observed, after, _ = _read_at(fd, target.name, metadata=True)
                    displaced = _read_at(fd, temporary, metadata=True)[1]
                    _check_target(name, target, fd)
                    valid = (_same_after_move(displaced, original)
                             and _same_after_move(after, staged) and observed == replacement)
                except (OSError, ValueError):
                    valid = False
                    after = None
                if not valid:
                    if after is not None and _same_after_move(after, staged):
                        current = _read_at(fd, target.name, metadata=True)[1]
                        if _same_after_move(current, staged):
                            _exchange(fd, temporary, target.name)
                            restored = _read_at(fd, temporary, metadata=True)[1]
                            if _same_after_move(restored, staged):
                                preserve = False
                            os.fsync(fd)
                    recovery = str(target.parent / temporary) if preserve else None
                    suffix = f"; both versions retained, recovery file: {recovery}" if recovery else "; concurrent edit restored"
                    raise FileConflict("File changed during atomic edit" + suffix, recovery)
                os.fsync(fd)
                os.unlink(temporary, dir_fd=fd)
                preserve = False
                os.fsync(fd)
            except Exception as exc:
                if committed:
                    recovery = getattr(exc, "recovery_path", None)
                    if recovery is None and preserve:
                        recovery = str(target.parent / temporary)
                    raise FileOutcomeUncertain(str(exc), target, recovery) from exc
                raise
            finally:
                if not preserve:
                    try:
                        os.unlink(temporary, dir_fd=fd)
                    except FileNotFoundError:
                        pass
                    except Exception as exc:
                        if committed:
                            raise FileOutcomeUncertain(str(exc), target) from exc
                        raise
    return {"path": str(target), "edited": True, "bytes": len(observed),
            "sha256": after["sha256"], "verified": True}


def ls(name="."):
    target = path(name)
    if not target.is_dir():
        raise ValueError("Expected a directory")
    entries = []
    used = 0
    truncated = False
    with os.scandir(target) as directory:
        for entry in directory:
            label = entry.name + ("/" if entry.is_dir(follow_symlinks=False) else "")
            if len(entries) >= MAX_ENTRIES or used + len(label) > MAX_RESULT:
                truncated = True
                break
            entries.append(label)
            used += len(label)
    return {"path": str(target), "entries": sorted(entries), "limit": MAX_ENTRIES,
            "truncated": truncated, "verified": True}
