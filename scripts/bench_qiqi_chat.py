#!/usr/bin/env python3
"""Qiqi chat benchmark: local LLM reply + GPT-SoVITS (qiqi) TTS per turn.

Measures per turn:
  * LLM time-to-first-token (TTFT), total LLM time, completion tokens, tok/s
  * TTS inference time (/synthesize) and whether the WAV is valid
  * end-to-end latency: user message -> first audio ready (TTFT + LLM total
    is the text latency; TTS on the full reply is the audio latency)
  * TTS voice-load state and GPU memory of the TTS process before/after

Uses only the local services: LLM :8081 (moonlight-minicpm5-2b), TTS :9880.
Writes JSON + Markdown into the output directory.
"""
from __future__ import annotations

import http.client
import json
import statistics as st
import subprocess
import sys
import tempfile
import time
from pathlib import Path

LLM_HOST, LLM_PORT, LLM_PATH = "127.0.0.1", 8081, "/v1/chat/completions"
LLM_MODEL = "moonlight-minicpm5-2b"
TTS_HOST, TTS_PORT = "127.0.0.1", 9880
VOICE = "qiqi"
SYSTEM = ("You are Moonlight's Qiqi: soft, gentle, warm. Reply in 1-2 short "
          "sentences of plain English.")
TURNS = [
    "Hi Qiqi, how are you feeling today?",
    "What is something small that made you happy recently?",
    "Can you give me one tip for staying focused?",
    "Do you think the rain is nice to listen to?",
    "What should I eat for a quick lunch?",
    "Tell me a short good night message.",
]
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="qiqi_chat_"))
OUT.mkdir(parents=True, exist_ok=True)


def tts_pid() -> int | None:
    try:
        out = subprocess.run(["systemctl", "--user", "show", "moonlight-tts", "-p", "MainPID"],
                             capture_output=True, text=True, timeout=5).stdout
        return int(out.strip().split("=")[1]) or None
    except Exception:
        return None


def tts_vram_mb(pid: int | None) -> int | None:
    if not pid:
        return None
    out = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,used_memory",
                          "--format=csv,noheader,nounits"],
                         capture_output=True, text=True, timeout=5).stdout
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 2 and parts[0] == str(pid) and parts[1].isdigit():
            return int(parts[1])
    return None


def health() -> dict:
    conn = http.client.HTTPConnection(TTS_HOST, TTS_PORT, timeout=20)
    conn.request("GET", "/health")
    raw = conn.getresponse().read()
    conn.close()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"voices_loaded": None, "error": "invalid health JSON"}


def llm_turn(history: list[dict], user: str) -> dict:
    msgs = [{"role": "system", "content": SYSTEM}] + history + [{"role": "user", "content": user}]
    body = json.dumps({"model": LLM_MODEL, "messages": msgs, "stream": True,
                       "stream_options": {"include_usage": True},
                       "max_tokens": 80, "temperature": 0.7}).encode()
    conn = http.client.HTTPConnection(LLM_HOST, LLM_PORT, timeout=300)
    t0 = time.perf_counter()
    conn.request("POST", LLM_PATH, body=body, headers={"Content-Type": "application/json"})
    resp = conn.getresponse()
    ttft, parts, usage = None, [], None
    try:
        while True:
            raw = resp.readline()
            if not raw:
                break
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            chunk = line[5:].strip()
            if chunk == "[DONE]":
                break
            try:
                obj = json.loads(chunk)
            except json.JSONDecodeError:
                continue
            if obj.get("usage"):
                usage = obj["usage"]
            for ch in obj.get("choices", []):
                delta = (ch.get("delta") or {}).get("content")
                if delta:
                    if ttft is None:
                        ttft = time.perf_counter() - t0
                    parts.append(delta)
    finally:
        conn.close()
    total = time.perf_counter() - t0
    return {"text": "".join(parts).strip(), "ttft_s": ttft, "llm_s": total, "usage": usage or {}}


def tts_synth(text: str) -> dict:
    body = json.dumps({"text": text, "voice": VOICE}).encode()
    conn = http.client.HTTPConnection(TTS_HOST, TTS_PORT, timeout=300)
    t0 = time.perf_counter()
    conn.request("POST", "/synthesize", body=body, headers={"Content-Type": "application/json"})
    resp = conn.getresponse()
    raw = resp.read()
    dt = time.perf_counter() - t0
    conn.close()
    return {"status": resp.status, "ok": raw[:4] == b"RIFF", "bytes": len(raw), "tts_s": dt}


def main() -> int:
    pid = tts_pid()
    h0 = health()
    print(f"[start] tts pid={pid} voices_loaded={h0.get('voices_loaded')} "
          f"tts_vram={tts_vram_mb(pid)}MiB", flush=True)
    if h0.get("voices_loaded") != [VOICE]:
        print(f"[warn] expected only {VOICE} loaded", flush=True)

    rows, history = [], []
    for i, user in enumerate(TURNS, 1):
        llm = llm_turn(history, user)
        reply = llm["text"] or "..."
        history = (history + [{"role": "user", "content": user},
                              {"role": "assistant", "content": reply}])[-8:]
        tts = tts_synth(reply)
        u = llm["usage"]
        ctok = u.get("completion_tokens") or 0
        row = {
            "turn": i, "user": user, "reply": reply,
            "llm_ttft_ms": round((llm["ttft_s"] or 0) * 1000, 1),
            "llm_total_ms": round(llm["llm_s"] * 1000, 1),
            "prompt_tokens": u.get("prompt_tokens"),
            "completion_tokens": ctok,
            "tok_per_s": round(ctok / llm["llm_s"], 1) if ctok and llm["llm_s"] else None,
            "tts_ms": round(tts["tts_s"] * 1000, 1),
            "tts_ok": tts["ok"] and tts["status"] == 200,
            "tts_wav_bytes": tts["bytes"],
            "e2e_text_to_audio_ms": round((llm["llm_s"] + tts["tts_s"]) * 1000, 1),
            "tts_vram_mib": tts_vram_mb(pid),
        }
        rows.append(row)
        print(f"[{i}] ttft={row['llm_ttft_ms']}ms llm={row['llm_total_ms']}ms "
              f"tok={ctok} ({row['tok_per_s']} tok/s) tts={row['tts_ms']}ms "
              f"ok={row['tts_ok']} e2e={row['e2e_text_to_audio_ms']}ms", flush=True)

    h1 = health()
    summary = {
        "voice": VOICE,
        "voices_loaded_end": h1.get("voices_loaded"),
        "turns": rows,
    }
    (OUT / "qiqi_chat.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    write_md(OUT / "qiqi_chat.md", rows, h1)
    print(f"[done] report={OUT / 'qiqi_chat.md'}", flush=True)
    return 0 if all(r["tts_ok"] for r in rows) else 1


def _s(vals: list) -> str:
    vals = [v for v in vals if v is not None]
    if not vals:
        return "n/a"
    return (f"mean {st.mean(vals):.1f} · median {st.median(vals):.1f} · "
            f"min {min(vals):.1f} · max {max(vals):.1f}")


def write_md(path: Path, rows: list, h1: dict) -> None:
    a = ["# Qiqi chat benchmark — local LLM + GPT-SoVITS TTS\n",
         f"Voice loaded at end: {h1.get('voices_loaded')}  ",
         f"TTS status: {'all turns ok' if all(r['tts_ok'] for r in rows) else 'FAILURES'}\n",
         "## Per turn\n",
         "| # | LLM TTFT ms | LLM total ms | tokens | tok/s | TTS ms | e2e text→audio ms | TTS VRAM MiB |",
         "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        a.append(f"| {r['turn']} | {r['llm_ttft_ms']} | {r['llm_total_ms']} | "
                 f"{r['completion_tokens']} | {r['tok_per_s']} | {r['tts_ms']} | "
                 f"{r['e2e_text_to_audio_ms']} | {r['tts_vram_mib']} |")
    a += ["\n## Aggregates\n",
          f"- LLM TTFT (ms): {_s([r['llm_ttft_ms'] for r in rows])}",
          f"- LLM total (ms): {_s([r['llm_total_ms'] for r in rows])}",
          f"- completion tokens: {_s([r['completion_tokens'] for r in rows])}",
          f"- tok/s: {_s([r['tok_per_s'] for r in rows])}",
          f"- TTS (ms): {_s([r['tts_ms'] for r in rows])}",
          f"- e2e text→audio (ms): {_s([r['e2e_text_to_audio_ms'] for r in rows])}",
          "\n## Transcript\n"]
    for r in rows:
        a.append(f"**{r['turn']}. user:** {r['user']}  ")
        a.append(f"**qiqi:** {r['reply']}\n")
    path.write_text("\n".join(a), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
