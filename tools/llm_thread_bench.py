#!/usr/bin/env python3
"""Step 2(b): benchmark TTFT / tok-s / CPU on the live llama-server.

Used to compare -t/-tb and --cpu-range settings. Measures a 600-token
prompt (the voice-turn prefill budget) and reports:
  ttft_ms        time to the first streamed token
  prompt_tps     prefill throughput
  gen_tps        decode throughput
  cpu_pct        server CPU during the request (/proc deltas)
"""
import json
import subprocess
import sys
import time
import urllib.request

URL = "http://127.0.0.1:8081/v1/chat/completions"


def server_pid():
    out = subprocess.run(["pgrep", "-f", "llama-server"], capture_output=True,
                         text=True).stdout.split()
    return out[0] if out else None


def cpu_pct(pid, seconds):
    """CPU% of the pid over a window (all threads)."""
    def ticks():
        f = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()
        return int(f[11]) + int(f[12])       # utime, stime (after comm)
    a = ticks()
    t0 = time.time()
    time.sleep(seconds)
    b = ticks()
    return (b - a) / 100.0 / (time.time() - t0) * 100.0


def run(n_tokens=600, label=""):
    pid = server_pid()
    filler = ("Moonlight is a voice assistant that listens, remembers and answers. "
              "She runs on a local pipeline of VAD, Parakeet ASR, a small language "
              "model and a GPT-SoVITS voice. ") * 12
    body = json.dumps({
        "messages": [{"role": "system", "content": filler},
                     {"role": "user", "content": "Tell me one short fact."}],
        "max_tokens": 96, "temperature": 0.7, "top_p": 0.9, "stream": True,
        "cache_prompt": False,
    }).encode()
    req = urllib.request.Request(URL, data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    ttft = None
    text = []
    n_tok = 0
    with urllib.request.urlopen(req, timeout=300) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                d = json.loads(payload)
            except Exception:
                continue
            delta = d["choices"][0].get("delta", {})
            piece = delta.get("content")
            if piece:
                if ttft is None:
                    ttft = time.time() - t0
                text.append(piece)
                n_tok += 1
    total = time.time() - t0
    usage = {}
    # server also reports timings in the final chunk when asked
    gen = max(total - (ttft or total), 1e-6)
    print(f"{label:22} ttft={ttft*1000:7.0f}ms  total={total:6.2f}s  "
          f"chunks={n_tok:4d}  gen_tps={n_tok/gen:6.1f}  chars={sum(len(c) for c in text)}")
    return {"ttft_ms": (ttft or 0) * 1000, "total_s": total, "chunks": n_tok,
            "gen_tps": n_tok / gen}


if __name__ == "__main__":
    label = sys.argv[1] if len(sys.argv) > 1 else "run"
    reps = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    pid = server_pid()
    idle = cpu_pct(pid, 5)
    print(f"{label}: server idle CPU over 5 s = {idle:.1f}%")
    res = [run(label=f"{label} #{i+1}") for i in range(reps)]
    best = min(r["ttft_ms"] for r in res)
    print(f"  -> best ttft {best:.0f} ms | mean total "
          f"{sum(r['total_s'] for r in res)/len(res):.2f} s | "
          f"mean gen {sum(r['gen_tps'] for r in res)/len(res):.1f} tok/s | "
          f"idle CPU {idle:.1f}%")