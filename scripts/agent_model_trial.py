"""Opt-in, temporary, CPU-only llama.cpp comparison for the isolated evaluator.

No production service, preference, accelerator allocation or persistent API key.
The server is authenticated, local-only and inherits no endpoint credentials.
"""

from contextlib import contextmanager
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time

from brain import provider, repair_admission

ROOT = Path(__file__).resolve().parents[1]
CANDIDATES = {
    "minicpm5-2b": ROOT/"models/MiniCPM5-2B-Q4_K_M.gguf",
    "lfm3-1.7b": ROOT/"models/starlight-production/LFM3-1.7B-QAD-Q4_0.gguf",
}


def _admitted(model):
    observed = repair_admission.check()
    if not observed["admitted"]:
        return False
    return observed["sample"]["available_mib"] > model.stat().st_size // 2**20 + 3072


@contextmanager
def trial(name):
    path = CANDIDATES[name].resolve(strict=True)
    if not _admitted(path):
        raise RuntimeError("Deferred CPU model comparison for memory pressure.")
    with tempfile.TemporaryDirectory(prefix="starlight-model-trial-") as tmp:
        key = secrets.token_hex(32)
        secret = Path(tmp)/"ticket"
        secret.write_text(key+"\n")
        secret.chmod(0o600)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}/v1"
        alias = "evaluation-"+name
        args = ["/usr/bin/setpriv","--no-new-privs","--pdeathsig","KILL",
                "/usr/bin/ionice","-c","3","/usr/bin/nice","-n","15",
                "/usr/bin/llama-server","--host","127.0.0.1","--port",str(port),
                "--api-key-file",str(secret),"--no-ui","--no-slots","--no-ui-mcp-proxy",
                "-m",str(path),"-a",alias,"--device","none","-ngl","0","--fit","off",
                "-np","1","--jinja","--no-context-shift","-c","12288",
                "-b","512","-ub","128","-t","4","-tb","6","-fa","on",
                "-ctk","q8_0","-ctv","q8_0","--cache-prompt",
                "--reasoning","on","--reasoning-budget","32"]
        env = {"PATH":"/usr/bin:/bin","HOME":tmp,"LANG":"C.UTF-8","TMPDIR":tmp,
               "CUDA_VISIBLE_DEVICES":"-1","GGML_VULKAN_VISIBLE_DEVICES":"-1"}
        with subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL,env=env,cwd=tmp,
                              start_new_session=True) as proc:
            try:
                deadline=time.monotonic()+110
                while proc.poll() is None and time.monotonic()<deadline:
                    try:
                        info=provider._fetch_json(base+"/models",key,timeout=1)
                    except (provider.ProviderError,TimeoutError,OSError):
                        time.sleep(.3)
                        continue
                    if not any(row.get("id")==alias for row in info.get("data",[])):
                        raise RuntimeError("Unexpected evaluation model.")
                    route=provider.resolve_local(base,cfg={"local_url":base,"local_model":alias},key=key)
                    if (route.model!=alias or route.native_tools is not True
                            or not route.llama_cpp or route.context!=12288):
                        raise RuntimeError("No matching native tool server with the requested context.")
                    yield route
                    return
                raise RuntimeError("CPU comparison server did not become ready.")
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:proc.wait(5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(3)
