#!/usr/bin/env bash
# Register a provisioned Starlight checkout and install its per-user CLI.
# Does not install/download GPU models or reset existing user setup.
set -euo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
py="${STARLIGHT_PYTHON:-}"
if [[ -z "$py" ]]; then
  if [[ -x "$root/.venv/bin/python" ]]; then py="$root/.venv/bin/python"
  elif [[ -x /opt/starlight-venvs/moonlight-v2/bin/python ]]; then py=/opt/starlight-venvs/moonlight-v2/bin/python
  else py="$(command -v python3)"; fi
fi
"$py" -c 'import sys; assert sys.version_info >= (3,10); import textual'
export STARLIGHT_INSTALL_ROOT="$root" STARLIGHT_INSTALL_PY="$py"
"$py" - <<'PY'
import json,os,tempfile,shutil,time
from pathlib import Path
root=Path(os.environ["STARLIGHT_INSTALL_ROOT"])
py=os.environ["STARLIGHT_INSTALL_PY"]
assert (root/"main.py").is_file()
config=os.environ.get("XDG_CONFIG_HOME")
base=Path(config) if config and Path(config).is_absolute() else Path.home()/".config"
cfg=base/"starlight"/"installation.json"
cfg.parent.mkdir(parents=True,exist_ok=True)
bin_dir=Path(os.environ.get("STARLIGHT_BIN_DIR") or Path.home()/".local/bin")
bin_dir.mkdir(parents=True,exist_ok=True)
def put(path,content,mode):
    temp=None
    try:
        with tempfile.NamedTemporaryFile(mode="w",dir=path.parent,delete=False) as f:
            temp=Path(f.name);f.write(content);f.flush();os.fsync(f.fileno())
        temp.chmod(mode);os.replace(temp,path)
    finally:
        if temp: temp.unlink(missing_ok=True)
launcher=bin_dir/"starlight"
source=root/"bin/starlight"
if not source.is_file():
    raise RuntimeError("Canonical launcher missing")
if launcher.is_symlink() and launcher.resolve()==source.resolve():
    pass
else:
    if os.path.lexists(launcher):
        # Replace only an existing launcher for this exact project, not
        # arbitrary commands installed by other packages.
        if launcher.is_symlink() or not launcher.is_file() or str(root) not in launcher.read_text(errors="replace"):
            raise RuntimeError(f"Existing unrelated launcher: {launcher}")
        backup=root/"local/backups/launchers"/f"starlight-{time.time_ns()}.sh"
        backup.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(launcher,backup)
    with tempfile.TemporaryDirectory(dir=bin_dir) as stage:
        link=Path(stage)/"starlight"
        link.symlink_to(source)
        os.replace(link,launcher)
put(cfg,json.dumps({"root":str(root),"python":py},indent=2)+"\n",0o600)
print("Registered engine:",root)
print("Launcher:",bin_dir/"starlight")
print("Run: starlight ui")
PY
