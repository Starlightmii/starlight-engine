#!/usr/bin/env python3
"""Inventory project-owned runtime paths and consolidate verified duplicates.

No model downloads, history deletion, general HOME cleanup, or privileged writes.
The existing XDG paths and virtualenv locations remain compatible.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT=Path(__file__).resolve().parents[1]
HOME=Path.home()
LOCAL=ROOT/"local"
SERVICES=ROOT/"services"
UNITS=HOME/".config/systemd/user"
SYSTEMD_RUNTIME=("starlight-ggml-tts.service","starlight-diagnostics.service","starlight-diagnostics.timer")
CORE_UNITS=("starlight-engine.service","starlight-asr.service","starlight-llm.service","starlight-voice-loop.service")

def xdg(var,default):
    v=os.getenv(var,"")
    return Path(v) if v and Path(v).is_absolute() else HOME/default

def digest(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        while chunk:=f.read(8*1024*1024):
            h.update(chunk)
    return h.hexdigest()

def atomic_link(path,target):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".starlight-link-",dir=path.parent) as tmp:
        link=Path(tmp)/"link"
        link.symlink_to(target,target_is_directory=target.is_dir())
        os.replace(link,path)

def checked_link(path,target):
    if path.exists() and path.resolve()==target.resolve():
        return
    if os.path.lexists(path):
        raise RuntimeError(f"Refusing to overwrite unrelated path: {path}")
    atomic_link(path,target)

def same_bytes(a,b):
    return a.is_file() and b.is_file() and a.stat().st_size==b.stat().st_size and digest(a)==digest(b)

def relocate_voice_assets():
    """Physically consolidate dedicated TTS assets on the same filesystem.
    Both owning services must be stopped; old locations remain symlinks.
    """
    for unit in ("starlight-voice-loop","starlight-ggml-tts"):
        state=subprocess.check_output(["systemctl","--user","show",unit,"-p","ActiveState","--value"],text=True).strip()
        if state not in ("inactive","failed"):
            raise RuntimeError(f"{unit} must be stopped first")
    moved=[]
    for source,destination in ((HOME/".hermes/moonlight-tts",LOCAL/"assets/voices"),
                               (HOME/".cache/gsv",LOCAL/"assets/gsv")):
        if source.is_symlink() and source.resolve()==destination.resolve() and destination.is_dir() and not destination.is_symlink():
            continue
        if not source.is_dir() or source.is_symlink():
            raise RuntimeError(f"Unexpected source directory: {source}")
        if not destination.is_symlink() or destination.resolve()!=source.resolve():
            raise RuntimeError(f"Expected inventory link: {destination}")
        if source.stat().st_dev!=destination.parent.stat().st_dev:
            raise RuntimeError("Refusing a cross-filesystem copy")
        if any(p.is_symlink() for p in source.rglob("*")):
            raise RuntimeError("Source contains symlinks requiring manual review")
        destination.unlink()
        try:
            os.rename(source,destination)
        except OSError:
            atomic_link(destination,source)
            raise
        try:
            atomic_link(source,destination)
            assert source.resolve()==destination.resolve()
        except Exception:
            if source.is_symlink(): source.unlink()
            os.rename(destination,source)
            atomic_link(destination,source)
            raise
        moved.append({"old":str(source),"canonical":str(destination)})
        print("Relocated:",source,"->",destination,flush=True)
    if moved:
        (LOCAL/"asset-relocation.json").write_text(json.dumps(moved,indent=2)+"\n")
    return moved

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply",action="store_true")
    p.add_argument("--relocate-voice-assets",action="store_true")
    args=p.parse_args()
    if args.relocate_voice_assets:
        relocate_voice_assets()
        return
    apply=args.apply
    state=xdg("XDG_STATE_HOME",".local/state")/"starlight"
    config=xdg("XDG_CONFIG_HOME",".config")/"starlight"
    data=xdg("XDG_DATA_HOME",".local/share")/"starlight"
    paths={
        "assets/voices":HOME/".hermes/moonlight-tts",
        "assets/gsv":HOME/".cache/gsv",
        "assets/voice-data":HOME/".hermes/moonlight-voice/data",
        "assets/models-external":Path("/opt/starlight-venvs/models"),
        "assets/training-datasets":Path("/opt/starlight-venvs/datasets"),
        "environments":Path("/opt/starlight-venvs"),
        "state":state,
        "settings":config,
        "app-data":data,
        "generated-audio":ROOT/"engines/tts/output",
        "memory-vault":HOME/"Documents/Starlight Memories",
    }
    print("Canonical source:",ROOT)
    for rel,path in paths.items():
        print(f"{'present' if path.exists() else 'missing':7} local/{rel} -> {path}")
        if apply and path.exists():
            checked_link(LOCAL/rel,path.resolve())
    canonical=ROOT/"models/MiniCPM5-2B-Q4_K_M.gguf"
    duplicate=Path("/opt/starlight-venvs/models/MiniCPM5-2B-Q4_K_M.gguf")
    reclaimed=0
    if canonical.is_file() and duplicate.is_file() and not duplicate.is_symlink():
        if same_bytes(canonical,duplicate):
            size=duplicate.stat().st_size
            print(f"Verified identical MiniCPM model: {size} bytes")
            if apply:
                if os.access(duplicate.parent,os.W_OK):
                    atomic_link(duplicate,canonical)
                    assert duplicate.resolve()==canonical.resolve()
                    reclaimed=size
                else:
                    print("Duplicate directory not writable; preserved")
        else:
            print("Model copies differ; preserved both")
    # systemd units remain installed where systemd expects them. The
    # repository is the sole editable source for verified identical units.
    linked=0
    for unit in CORE_UNITS:
        source=SERVICES/unit
        installed=UNITS/unit
        if installed.is_symlink() and installed.resolve()==source.resolve():
            continue
        if same_bytes(source,installed):
            print("Identical unit:",unit)
            if apply:
                atomic_link(installed,source); linked+=1
        elif installed.exists():
            print("Divergent unit preserved:",unit)
    for unit in SYSTEMD_RUNTIME:
        source=ROOT/"runtime"/unit
        if source.is_file():
            print("Runtime unit:",unit,"(canonical runtime/)")
    # Capture machine-specific drop-ins under ignored local/ so there is no
    # second editable copy and no accidental publication of host settings.
    for unit in ("starlight-asr.service","starlight-llm.service","starlight-ggml-tts.service"):
        folder=UNITS/(unit+".d")
        for installed in sorted(folder.glob("*.conf")):
            if installed.is_symlink():
                continue
            target=LOCAL/"systemd"/(unit+".d")/installed.name
            print("Host override:",installed.name,unit)
            if apply:
                target.parent.mkdir(parents=True,exist_ok=True)
                if target.exists() and not same_bytes(installed,target):
                    print("Divergent host override preserved:",installed);continue
                if not target.exists():
                    shutil.copy2(installed,target)
                assert same_bytes(installed,target)
                atomic_link(installed,target);linked+=1
    # Explicitly allow only known generated, ignored cache entries. Never
    # traverse symlinked model/state/data paths or dependency directories.
    cache_names={"__pycache__",".pytest_cache",".ruff_cache"}
    skip={".git","node_modules",".venv","local","models","output","data"}
    removed=0
    for base,dirs,files in os.walk(ROOT,followlinks=False,topdown=True):
        for name in list(dirs):
            path=Path(base)/name
            if path.is_symlink() or name in skip:
                dirs.remove(name)
            elif name in cache_names:
                dirs.remove(name)
                if apply:
                    if subprocess.run(["git","check-ignore","-q",str(path.relative_to(ROOT))],cwd=ROOT).returncode==0:
                        shutil.rmtree(path)
                        removed+=1
    report=ROOT/"snapshot_report.html"
    if report.is_file() and not report.is_symlink():
        if subprocess.run(["git","check-ignore","-q","snapshot_report.html"],cwd=ROOT).returncode==0 and apply:
            report.unlink()
            removed+=1
    if apply:
        manifest=LOCAL/"inventory.json"
        manifest.write_text(json.dumps({"root":str(ROOT),"paths":{k:str(v) for k,v in paths.items()},
             "duplicate_bytes_reclaimed":reclaimed,"units_linked":linked,"generated_cache_entries_removed":removed},indent=2)+"\n")
        print(f"Reclaimed duplicate model bytes: {reclaimed}; linked units/overrides: {linked}; removed generated cache entries: {removed}")
    else:
        print("Inventory only. Use --apply to create links and remove verified duplicates/caches.")
if __name__=="__main__":
    main()
