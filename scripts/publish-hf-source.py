#!/usr/bin/env python3
"""Mirror a committed Starlight Engine source snapshot to a private HF dataset."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

ROOT=Path(__file__).resolve().parents[1]

def git(*args):
    return subprocess.check_output(["git","-C",str(ROOT),*args],text=True).strip()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo",help="Authenticated owner/starlight-engine (dataset)")
    p.add_argument("--revision",help="Explicit reviewed commit SHA; default HEAD requires a clean tracked tree")
    p.add_argument("--apply",action="store_true")
    a=p.parse_args()
    if a.revision is not None and not re.fullmatch(r"[a-f0-9]{40}",a.revision):
        p.error("Use an explicit full reviewed commit SHA")
    rev=git("rev-parse","--verify",(a.revision or "HEAD")+"^{commit}")
    if a.revision is None and git("status","--porcelain","--untracked-files=no"):
        p.error("Commit the reviewed source or select its exact SHA with --revision")
    # git archive below reads only the explicitly committed tree; local
    # configuration and runtime changes cannot enter the source mirror.
    names=git("ls-tree","-r","--name-only",rev).splitlines()
    deny=(".aws/",".hermes/",".codex/",".pi/","local/","logs/","reports/","models/","tests/asr_fixtures/")
    if any(n.startswith(deny) or n.endswith((".gguf",".safetensors",".ckpt",".sqlite3",".jsonl")) for n in names):
        p.error("Source revision contains private/runtime/model paths; review the tree")
    print("Source revision",rev,"files",len(names))
    if not a.apply:
        print("Review only. Authenticate with the official HF client and rerun with --apply.")
        return
    try:from huggingface_hub import HfApi,CommitOperationAdd
    except ImportError:p.error("Install huggingface_hub in a dedicated environment")
    api=HfApi()
    try:owner=api.whoami()["name"]
    except Exception as e:p.error("Hugging Face login unavailable ("+type(e).__name__+")")
    repo=a.repo or owner+"/starlight-engine"
    if repo!=owner+"/starlight-engine":p.error("Use the authenticated account's dedicated starlight-engine dataset")
    try:
        api.create_repo(repo,repo_type="dataset",private=True,exist_ok=True)
        info=api.repo_info(repo,repo_type="dataset")
    except Exception as e:p.error("HF repository unavailable ("+type(e).__name__+")")
    if info.private is not True:p.error("Refusing to publish to a non-private source repository")
    with tempfile.TemporaryDirectory(prefix="starlight-release-") as td:
        folder=Path(td); archive=folder/"starlight-engine.tar.gz"
        with archive.open("wb") as f:
            subprocess.run(["git","-C",str(ROOT),"archive","--format=tar.gz","--prefix=starlight-engine/",rev],stdout=f,check=True)
        sha=hashlib.sha256(archive.read_bytes()).hexdigest()
        manifest={"github":"https://github.com/Starlightmii/starlight-engine","commit":rev,"sha256":sha,
                  "bytes":archive.stat().st_size,"kind":"source-only snapshot"}
        (folder/"manifest.json").write_text(json.dumps(manifest,indent=2)+"\n")
        prefix="releases/"+rev
        ops=[CommitOperationAdd(path_in_repo=prefix+"/"+n,path_or_fileobj=str(folder/n)) for n in ("starlight-engine.tar.gz","manifest.json")]
        existing=set(api.list_repo_files(repo,repo_type="dataset"))
        if "README.md" not in existing:
            card="---\ntags:\n- software\n---\n# Starlight Engine\n\nPrivate source snapshots of the Linux voice assistant. No model bundles or credentials are included. Source of truth: https://github.com/Starlightmii/starlight-engine. Each release has its own SHA-256 manifest.\n"
            (folder/"README.md").write_text(card)
            ops.append(CommitOperationAdd(path_in_repo="README.md",path_or_fileobj=str(folder/"README.md")))
        if prefix+"/manifest.json" in existing or prefix+"/starlight-engine.tar.gz" in existing:
            p.error("Snapshot already exists; inspect the existing manifest instead of overwriting")
        try:result=api.create_commit(repo,repo_type="dataset",operations=ops,commit_message="Starlight Engine source "+rev[:12])
        except Exception as e:p.error("HF upload unconfirmed ("+type(e).__name__+"); inspect the repository before retrying")
        files=set(api.list_repo_files(repo,repo_type="dataset"))
        if not {prefix+"/manifest.json",prefix+"/starlight-engine.tar.gz"}<=files:p.error("Upload receipt not verified")
        print("Verified snapshot:",repo,prefix,"SHA-256",sha,"commit",getattr(result,"oid",None))
if __name__=="__main__":main()
