#!/usr/bin/env python3
"""LLM tok/s benchmark for the voice-stack llama-server (:8081).
Measures prompt-eval (prefill) + generation speed at realistic voice-turn
prompt lengths. Zero API params — plain stdlib, run under the system python.
"""
import json
import statistics
import time
import urllib.error
import urllib.request

URL = "http://127.0.0.1:8081/v1/chat/completions"
MODEL = "moonlight-minicpm5-2b"
FILLER = ("The quick brown fox jumps over the lazy dog near the riverbank while "
          "morning mist rises above the quiet hills and birds begin to sing. ")


def ask(prompt_chars: int, max_tokens: int):
    prompt = FILLER * (prompt_chars // len(FILLER) + 1)
    prompt = prompt[:prompt_chars] + "\n\nReply in about 80 words."
    body = json.dumps({
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "stream": True,  # stream so we can time TTFT and decode separately
    }).encode()
    req = urllib.request.Request(URL, data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    ttft = None
    toks = 0
    tok_times = []
    with urllib.request.urlopen(req, timeout=180) as r:  # noqa: B310 — URL is a hardcoded 127.0.0.1 constant, no external input
        for raw in r:
            line = raw.decode().strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                d = json.loads(data)
            except json.JSONDecodeError:
                continue
            delta = (d.get("choices") or [{}])[0].get("delta", {})
            c = delta.get("content") or ""
            if c:
                now = time.perf_counter()
                if ttft is None:
                    ttft = now - t0
                toks += 1
                tok_times.append(now)
    total = time.perf_counter() - t0
    # usage from final chunk not parsed; estimate toks by content pieces + decode span
    decode = (tok_times[-1] - tok_times[0]) if len(tok_times) > 1 else 0
    tps = (toks - 1) / decode if decode > 0 else 0
    return {"prompt_chars": prompt_chars, "tok_pieces": toks, "ttft_s": ttft,
            "total_s": total, "decode_tok_s": tps}


def main():
    print("== MiniCPM5-2B @ :8081 — warmup ==")
    ask(400, 40)
    rows = []
    for pc in (400, 1200, 3000, 8000):   # tiny chat → ASR context → long convo
        for mt in (120, 400):
            r = ask(pc, mt)
            rows.append(r)
            print(f"prompt~{pc:>5}ch  gen<={mt:>3}t  ttft={r['ttft_s']:5.2f}s  "
                  f"total={r['total_s']:5.2f}s  decode={r['decode_tok_s']:5.1f} tok/s")
    tps = [r["decode_tok_s"] for r in rows if r["decode_tok_s"] > 0]
    ttfts = [r["ttft_s"] for r in rows]
    print(f"\nmedian decode: {statistics.median(tps):.1f} tok/s  "
          f"(min {min(tps):.1f} / max {max(tps):.1f})")
    print(f"median TTFT:   {statistics.median(ttfts):.2f}s  (max {max(ttfts):.2f}s)")


if __name__ == "__main__":
    main()
