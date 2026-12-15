"""Fetch only the two requested model files, resume at verified range boundaries."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib, json, os, re, shutil, stat, subprocess, time
from pathlib import Path
from storage_guard import require_space

MODELS=[
 ("LiquidAI/LFM3-1.7B-GGUF","LFM3-1.7B-QAD-Q4_0.gguf",1150000000),
 ("rasyosef/LFM3-1.7B-DSpark-GGUF","LFM3-1.7B-DSpark-Q8_0.gguf",390000000),
]
CHUNK=16*1024*1024
CURL=["curl","-fsSL","--proto","=https","--proto-redir","=https","--connect-timeout","12"]
DEST=Path("models/starlight-benchmark")

def metainfo(url):
    headers=subprocess.check_output([*CURL,"--head","--max-time","45",url],text=True)
    return (int(re.search(r"(?im)^x-linked-size:\s*(\d+)",headers)[1]),
            re.search(r'(?im)^x-linked-etag:\s*"?([0-9a-f]{64})',headers)[1])

def fetch(url, begin, end, size):
    want=end-begin+1
    # Include a fresh signed URL for each exact public range; don't store it.
    flags=[*CURL,"--max-time","120","--retry","2","--max-filesize",str(want),
           "-r",f"{begin}-{end}","-w","\nRANGE:%{http_code}:%header{content-range}",url]
    data=subprocess.check_output(flags,timeout=280)
    body,sep,footer=data.rpartition(b"\nRANGE:")
    if not sep or footer != f"206:bytes {begin}-{end}/{size}".encode() or len(body)!=want:
        raise RuntimeError(f"Range response rejected: {begin}-{end}")
    return begin,body

def verify(path,size,sha):
    if path.is_symlink() or path.stat().st_size!=size:
        raise RuntimeError(f"Size/path mismatch: {path}")
    with path.open("rb") as f:
        magic=f.read(4);f.seek(0)
        if magic!=b"GGUF" or hashlib.file_digest(f,"sha256").hexdigest()!=sha:
            raise RuntimeError(f"GGUF SHA-256 mismatch: {path}")

def run():
    import fcntl
    DEST.mkdir(exist_ok=True)
    with (DEST/".range.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        done=[]
        for repo,name,cap in MODELS:
            if not (DEST/name).exists():require_space(DEST,cap)
            url=f"https://huggingface.co/{repo}/resolve/main/{name}?download=true"
            size,sha=metainfo(url)
            if not 0<size<=cap: raise RuntimeError("Unexpected model size")
            target=DEST/name
            bridge=DEST/(name+".part")
            scratch=DEST/(name+".ranges")
            receipt=DEST/(name+".ranges.json")
            if not target.exists():
                require_space(DEST,size)
                prior=json.loads(receipt.read_text()) if receipt.exists() else {"sha256":sha,"done":[]}
                if prior["sha256"]!=sha: raise RuntimeError("Changed model revision; staging left untouched")
                complete=set(prior["done"])
                if not scratch.exists(): complete.clear()
                flags=os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW
                fd=os.open(scratch,flags,0o600)
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):raise RuntimeError("Unexpected staging file")
                    os.ftruncate(fd,size)
                    pieces=[(i,min(i+CHUNK,size)-1) for i in range(0,size,CHUNK)]
                    def put(begin, bytes_):
                        offset=0
                        while offset < len(bytes_):
                            n=os.pwrite(fd,bytes_[offset:],begin+offset)
                            if not n:raise RuntimeError("Short file write")
                            offset+=n
                        os.fsync(fd)
                        complete.add(begin)
                        temp=receipt.with_suffix(".new")
                        temp.write_text(json.dumps({"sha256":sha,"done":sorted(complete)})+"\n")
                        temp.replace(receipt)
                    if bridge.is_file() and not bridge.is_symlink():
                        with bridge.open("rb") as src:
                            old_size=bridge.stat().st_size
                            for begin,end in pieces:
                                if begin in complete:continue
                                if end>=old_size:break
                                src.seek(begin);body=src.read(end-begin+1)
                                if len(body)!=end-begin+1:break
                                put(begin,body)
                    print(name,len(complete),"/",len(pieces),"chunks reused",flush=True)
                    with ThreadPoolExecutor(max_workers=4) as workers:
                        jobs=[workers.submit(fetch,url,begin,end,size) for begin,end in pieces if begin not in complete]
                        for task in as_completed(jobs):
                            begin,body=task.result();put(begin,body)
                            print(name,len(complete),"/",len(pieces),flush=True)
                    verify(scratch,size,sha)
                    scratch.replace(target)
                    receipt.unlink(missing_ok=True)
                finally:
                    os.close(fd)
            else:
                verify(target,size,sha)
            bridge.unlink(missing_ok=True)
            done.append(dict(file=str(target),size=size,sha256=sha,source=url))
            print("Verified",name,size,sha,flush=True)
        Path("reports/starlight-llm-downloads-20261212.json").write_text(json.dumps(done,indent=2)+"\n")

if __name__=="__main__":run()
