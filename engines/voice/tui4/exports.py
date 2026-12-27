"""Local operator exports, written only after a deliberate UI action."""
from __future__ import annotations

import os
from pathlib import Path
import stat
import tempfile


def write_report(name: str, content: str, *, append: bool = False) -> Path:
    """Save a private report under the same state root as UI preferences."""
    root = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not root.is_absolute():
        root = Path.home() / ".local/state"
    directory = root / "starlight/tui"
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    path = directory / name
    if path.parent != directory or path.is_symlink():
        raise OSError("Invalid report destination")
    if append:
        # Never follow a redirected log or send transcripts to a pipe.
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT |
                     os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as output:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_nlink != 1):
                raise OSError("Invalid log destination")
            os.fchmod(fd, 0o600)
            output.write(content)
    else:
        # A partial write (for example a full disk) keeps the previous report.
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                         dir=directory, delete=False) as output:
            tmp = Path(output.name)
            try:
                output.write(content)
                output.flush()
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
    return path
