#!/usr/bin/env python3
"""Install the optional CPU keyword listener and service start conditions.

Run with the voice environment's Python. Never starts, stops, enables or
schedules services. The destination must be on the specified mounted volume.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

REPO = Path(__file__).resolve().parents[1]
MOUNT = Path("/run/media/starlight/Data Storage")
NAME = "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/{NAME}.tar.bz2"
SHA256 = "f170013b4716e41b62b9bfd809687c207cef798ef9bc6534d524e17af9b6561a"
GUARDS = {"starlight-asr": "stt", "parakeet-asr": "stt",
          "starlight-llm": "llm", "starlight-ggml-tts": "tts"}
MARKER = "# Managed by Starlight install_power_modes.py\n"


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def validate_volume(volume):
    """Read-only preflight shared with the full local installer."""
    volume = volume.expanduser().resolve()
    if not volume.is_mount() or volume == Path("/") or volume.stat().st_dev == Path("/").stat().st_dev:
        raise SystemExit(f"Mount the data disk at {volume} first. Nothing downloaded.")
    folder = volume / "Models/sherpa-kws"
    if not folder.resolve().is_relative_to(volume):
        raise SystemExit("KWS folder must stay on the mounted volume.")
    return volume


def install_model(volume, state):
    volume = validate_volume(volume)
    folder = volume / "Models/sherpa-kws"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    if folder.stat().st_dev != volume.stat().st_dev:
        raise SystemExit("Unexpected KWS filesystem.")
    link = state / "models/sherpa-kws"
    if (link.is_symlink() or link.exists()) and (not link.is_symlink() or link.resolve() != folder):
        raise SystemExit(f"Existing model location differs. Preserved {link}.")
    archive = folder / (NAME + ".tar.bz2")
    with tempfile.TemporaryDirectory(dir=folder, prefix=".install-") as wd:
        if not archive.exists():
            download = Path(wd) / archive.name
            subprocess.run(["curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
                            "--max-time", "300", "--retry", "2", URL, "-o", str(download)], check=True)
            if digest(download) != SHA256:
                raise SystemExit("KWS checksum mismatch. Existing model unchanged.")
            download.replace(archive)
        if archive.is_symlink() or digest(archive) != SHA256:
            raise SystemExit("Invalid KWS archive. Check the existing copy.")
        pending = []
        with tarfile.open(archive, "r:bz2") as tar:
            for entry in tar:
                if entry.isdir():
                    continue
                relative = Path(entry.name).relative_to(NAME)
                target = folder / relative
                if (not entry.isfile() or ".." in relative.parts or target.is_symlink()
                        or not target.resolve().is_relative_to(folder)):
                    raise SystemExit("Unexpected model file.")
                stage = Path(wd) / relative
                stage.parent.mkdir(exist_ok=True, parents=True)
                with tar.extractfile(entry) as source, stage.open("wb") as dest:
                    shutil.copyfileobj(source, dest)
                if target.exists():
                    if digest(stage) != digest(target):
                        raise SystemExit(f"Existing model file differs. Preserved {target}.")
                else:
                    pending.append((stage, target))
        for stage, target in pending:
            target.parent.mkdir(exist_ok=True, parents=True)
            stage.replace(target)
    link.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not link.is_symlink():
        link.symlink_to(folder, target_is_directory=True)
    return link


def systemd_quote(path):
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"').replace("%","%%").replace("$","$$") + '"'


def install_guards(user_dir):
    script = REPO / "engines/voice/power_modes.py"
    for unit, component in GUARDS.items():
        drop_in = user_dir / f"{unit}.service.d/70-starlight-power.conf"
        command = f"{systemd_quote(sys.executable)} -B {systemd_quote(script)} --check-start {component}"
        content = f"{MARKER}[Service]\nExecCondition={command}\n"
        if drop_in.is_symlink() or (drop_in.exists() and not drop_in.read_text().startswith(MARKER)):
            raise SystemExit(f"Unmanaged drop-in preserved at {drop_in}")
        if drop_in.exists() and drop_in.read_text() == content:
            continue
        drop_in.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=drop_in.parent, delete=False) as f:
            f.write(content)
        os.replace(f.name, drop_in)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True, timeout=30)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--volume", type=Path, default=MOUNT, help="mounted data disk")
    parser.add_argument("--skip-guards", action="store_true", help="install only the keyword listener")
    args = parser.parse_args()
    sys.path.insert(0, str(REPO / "engines/voice"))
    import control_state
    os.umask(0o077)
    link = install_model(args.volume, control_state.directory())
    subprocess.run([sys.executable,"-m","pip","--disable-pip-version-check","install","--no-cache-dir",
                    "--only-binary=:all:","sherpa-onnx==2.0.4","sentencepiece>=0.2,<0.3"],check=True)
    from wake_lock import CpuSpotter
    CpuSpotter(("starlight wake up",), directory=link)
    print("CPU keyword model verified", link)
    if not args.skip_guards:
        config = Path(os.environ.get("XDG_CONFIG_HOME", ""))
        config = config if config.is_absolute() else Path.home() / ".config"
        install_guards(config / "systemd/user")
        print("Power start conditions installed. Service activation unchanged.")


if __name__ == "__main__":
    main()
