#!/usr/bin/env python3
"""Review and explicitly fetch named Hugging Face model files at a pinned commit."""
import argparse
import hashlib
from pathlib import Path,PurePosixPath
import re
import os
import tempfile
from storage_guard import require_space

def digest(path):
    h=hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda:stream.read(1024*1024),b""):h.update(block)
    return h.hexdigest()

def verify(path,size,sha):
    return path.is_file() and not path.is_symlink() and path.stat().st_size==size and (sha is None or digest(path)==sha)

def safe_file(name):
    p=PurePosixPath(name)
    if p.is_absolute() or not p.parts or any(x in ("..",".","") for x in p.parts) or "\\" in name or p.as_posix()!=name:
        raise ValueError("Unsafe model filename")
    return p

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo",required=True)
    p.add_argument("--revision",required=True)
    p.add_argument("--file",action="append",required=True)
    p.add_argument("--dest",type=Path,required=True)
    p.add_argument("--apply",action="store_true")
    a=p.parse_args()
    if not re.fullmatch(r"[a-f0-9]{40}",a.revision):p.error("Use a full pinned commit SHA")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+",a.repo):p.error("Use OWNER/REPO")
    try:names=[safe_file(x) for x in a.file]
    except ValueError as e:p.error(str(e))
    if len(set(names))!=len(names):p.error("Duplicate files")
    root=a.dest.expanduser().absolute()
    if any(q.is_symlink() for q in [root,*root.parents]):p.error("Use a real destination path, not a symlink")
    try:
        from huggingface_hub import HfApi,hf_hub_download
    except ImportError:p.error("Install huggingface_hub in a dedicated environment")
    try:info=HfApi().model_info(a.repo,revision=a.revision,files_metadata=True)
    except Exception as e:p.error("Model metadata unavailable ("+type(e).__name__+"); check login and repository access")
    if info.sha!=a.revision:p.error("Revision mismatch")
    metadata={x.rfilename:x for x in info.siblings or []}
    plan=[]
    for name in names:
        key=str(name);row=metadata.get(key)
        if row is None or type(row.size) is not int or row.size<0:p.error("Missing size metadata for "+key)
        sha=getattr(row.lfs,"sha256",None)
        if isinstance(row.lfs,dict):sha=row.lfs.get("sha256")
        dest=root/name
        if any(q.is_symlink() for q in [dest,*dest.parents]):p.error("Symlink in destination")
        if os.path.lexists(dest):
            if not verify(dest,row.size,sha):p.error("Existing file differs: "+key)
            print("REUSE",key,row.size,"bytes")
        else:
            plan.append((key,row.size,sha,dest))
            print("FETCH",key,row.size,"bytes","SHA-256 available" if sha else "size checked")
    required=sum(x[1] for x in plan)
    print("Pinned revision",info.sha,"download bytes",required)
    if required:
        try:require_space(root,required)
        except RuntimeError as e:p.error(str(e))
    if not a.apply:
        print("Review only; no model files downloaded.")
        return
    root.mkdir(parents=True,exist_ok=True)
    for name,size,sha,dest in plan:
        require_space(root,size)
        # Keep the download and verification in a same-filesystem staging
        # directory. Never replace a pre-existing file.
        with tempfile.TemporaryDirectory(prefix=".starlight-model-",dir=root) as tmp:
            try:local=Path(hf_hub_download(a.repo,name,revision=a.revision,local_dir=tmp))
            except Exception as e:p.error("Download failed ("+type(e).__name__+")")
            if not verify(local,size,sha):p.error("Downloaded file verification failed: "+name)
            dest.parent.mkdir(parents=True,exist_ok=True)
            os.link(local,dest)
        print("VERIFIED",name)
if __name__=="__main__":main()
