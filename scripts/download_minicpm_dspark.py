"""Resumable, checksum-pinned MiniCPM DSpark draft download. No service changes."""
from __future__ import annotations
import fcntl, hashlib, json, os, resource, shutil, subprocess
from pathlib import Path
from storage_guard import require_space

ROOT=Path(__file__).resolve().parents[1]
DEST=ROOT/"models/starlight-production"
NAME="MiniCPM5-2B-DSpark-Q8_0.gguf"
SHA="c23c6a80bf004bcff1655c87bc1b3eefff20a4f468347de9b06826be54687e21"
URL=f"https://huggingface.co/aj9o9/MiniCPM5-2B-DSpark-GGUF/resolve/main/{NAME}?download=true"
REPORT=ROOT/"reports/minicpm-dspark-draft-20261212.json"

def valid(path):
    if path.is_symlink() or not path.is_file() or not 300_000_000<=path.stat().st_size<=380_000_000:return False
    with path.open("rb") as f:
        if f.read(4)!=b"GGUF":return False
        f.seek(0)
        return hashlib.file_digest(f,"sha256").hexdigest()==SHA

def main():
    DEST.mkdir(exist_ok=True)
    assert not DEST.is_symlink()
    dest=DEST/NAME
    part=DEST/(NAME+".part")
    lock=DEST/".minicpm-dspark-draft.lock"
    assert not lock.is_symlink()
    with lock.open("a") as guard:
        fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if not valid(dest):
            if dest.exists() or dest.is_symlink():
                raise RuntimeError("Existing final filename does not match expected GGUF")
            if part.is_symlink() or part.exists() and not part.is_file():
                raise RuntimeError("Unexpected partial file")
            external=Path("/run/media/starlight/Data Storage/Models")/NAME
            if valid(external):
                require_space(DEST,external.stat().st_size)
                assert not part.exists()
                with part.open("xb") as out,external.open("rb") as data:
                    shutil.copyfileobj(data,out)
            elif not valid(part):
                require_space(DEST,380_000_000)
                old=part.stat().st_size if part.exists() else 0
                if old>=380_000_000:raise RuntimeError("Existing partial is oversized")
                def cap():
                    resource.setrlimit(resource.RLIMIT_FSIZE,(380_000_000,380_000_000))
                proc=subprocess.run(["curl","--fail","--location","--proto","=https","--proto-redir","=https",
                                     "--connect-timeout","20","--max-time","1200","--speed-time","100","--speed-limit","1024",
                                     "--continue-at","-","--output",str(part),"--silent","--show-error",URL],
                                    check=False,timeout=1220,preexec_fn=cap)
                if proc.returncode and not valid(part):
                    raise RuntimeError(f"curl exited {proc.returncode}; partial retained")
            if not valid(part):raise RuntimeError("Published SHA-256 or GGUF header mismatch; file not loaded")
            os.link(part,dest);part.unlink()
        data=dict(path=str(dest),sha256=SHA,size=dest.stat().st_size,source=URL)
        REPORT.write_text(json.dumps(data,indent=2)+"\n")
        print(f"Verified draft: {data['size']} bytes, SHA-256 {SHA}",flush=True)

if __name__=="__main__":main()

