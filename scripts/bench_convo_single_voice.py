#!/usr/bin/env python3
"""Single-voice TTS + local LLM convo benchmark.

Checks:
  1. TTS keeps at most ONE GPT-SoVITS voice resident at a time (6GB card).
     Probed via /health voices_loaded after every turn.
  2. Local LLM (:8081, moonlight-minicpm5-2b) runs a 10-turn convo:
     5 turns as Moonlight (Qiqi voice), 5 as Zero Two (Hu Tao / mi engine).
  3. Per turn: LLM TTFT, LLM total, completion tokens, tok/s, TTS synth time.
Output: convo_bench.json + convo_report.md. Uses /synthesize (no playback).
"""
from __future__ import annotations

import http.client
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

LLM_HOST, LLM_PORT, LLM_PATH = "127.0.0.1", 8081, "/v1/chat/completions"
LLM_MODEL = "moonlight-minicpm5-2b"
TTS_HOST, TTS_PORT = "127.0.0.1", 9880
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="convo_bench_"))
OUT.mkdir(parents=True, exist_ok=True)

PERSONAS = {
    "moonlight": {"tts_voice": "qiqi", "system":
                  "You are Moonlight's Qiqi: soft, gentle, warm. Reply in 1-2 short "
                  "sentences of plain English."},
    "zero_two": {"tts_voice": "zero_two", "system":
                 "You are Zero Two: poetic and protective, you call the user 'darling'. "
                 "Reply in 1-2 short sentences of plain English."},
}

USER_TURNS = [
    "Hi, how are you feeling today?",
    "What is something small that made you happy recently?",
    "Can you give me one tip for staying focused?",
    "Do you think the rain is nice to listen to?",
    "What should I eat for a quick lunch?",
]
PLAN = [("moonlight", t) for t in USER_TURNS] + [("zero_two", t) for t in USER_TURNS]


def _post_json(host, port, path, payload, timeout=300):
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    body = json.dumps(payload).encode()
    t0 = time.perf_counter()
    conn.request("POST", path, body=body, headers={"Content-Type": "application/json"})
    resp = conn.getresponse()
    return conn, resp, t0


def health():
    conn = http.client.HTTPConnection(TTS_HOST, TTS_PORT, timeout=20)
    conn.request("GET", "/health")
    raw = conn.getresponse().read()
    conn.close()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"error": "invalid health JSON"}


def llm_turn(system, history, user):
    """Streaming call so time-to-first-token is measurable."""
    msgs = [{"role": "system", "content": system}] + history + [{"role": "user", "content": user}]
    body = {"model": LLM_MODEL, "messages": msgs, "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": 80, "temperature": 0.7}
    conn, resp, t0 = _post_json(LLM_HOST, LLM_PORT, LLM_PATH, body)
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
    return {"text": "".join(parts).strip(), "ttft_s": ttft,
            "llm_total_s": time.perf_counter() - t0, "usage": usage}


def tts_synth(voice, text):
    conn, resp, t0 = _post_json(TTS_HOST, TTS_PORT, "/synthesize",
                                {"text": text, "voice": voice})
    try:
        raw = resp.read()
    finally:
        conn.close()
    return {"ok": raw[:4] == b"RIFF", "bytes": len(raw),
            "synth_s": time.perf_counter() - t0, "status": resp.status}


def _engines(names):
    # zero_two borrows the mi engine, so {mi, zero_two} is ONE resident engine.
    return {("mi" if n == "zero_two" else n) for n in names}


def main():
    h0 = health()
    print(f"[start] tts voices_loaded={h0.get('voices_loaded')} vram={h0.get('vram_mb')}MB", flush=True)
    loaded_log = [("start", list(h0.get("voices_loaded", [])))]
    history = {p: [] for p in PERSONAS}
    results = []

    for i, (persona, user) in enumerate(PLAN, 1):
        cfg = PERSONAS[persona]
        t_turn0 = time.perf_counter()
        llm = llm_turn(cfg["system"], history[persona], user)
        reply = llm["text"] or "..."
        history[persona] = (history[persona] + [
            {"role": "user", "content": user},
            {"role": "assistant", "content": reply}])[-6:]

        tts = tts_synth(cfg["tts_voice"], reply)
        h = health()
        loaded = list(h.get("voices_loaded", []))
        loaded_log.append((f"turn{i}:{persona}", loaded))

        usage = llm["usage"] or {}
        row = {
            "turn": i, "persona": persona, "tts_voice": cfg["tts_voice"],
            "user": user, "reply": reply,
            "llm_ttft_s": llm["ttft_s"], "llm_total_s": llm["llm_total_s"],
            "llm_completion_tokens": usage.get("completion_tokens"),
            "llm_prompt_tokens": usage.get("prompt_tokens"),
            "tts_synth_s": tts["synth_s"], "tts_ok": tts["ok"],
            "tts_wav_bytes": tts["bytes"], "turn_wall_s": time.perf_counter() - t_turn0,
            "voices_loaded_after": loaded, "vram_mb_after": h.get("vram_mb"),
        }
        results.append(row)
        print(f"[{i:02d}] {persona:9s} ttft={row['llm_ttft_s'] or 0:.2f}s "
              f"llm={row['llm_total_s']:.2f}s tok={row['llm_completion_tokens']} "
              f"tts={row['tts_synth_s']:.2f}s loaded={loaded}", flush=True)

    violations = [(tag, names) for tag, names in loaded_log if len(_engines(names)) > 1]
    single_voice_ok = not violations
    (OUT / "convo_bench.json").write_text(json.dumps({
        "single_voice_ok": single_voice_ok, "violations": violations,
        "loaded_log": loaded_log, "turns": results}, indent=2, ensure_ascii=False))
    write_report(OUT / "convo_report.md", results, single_voice_ok, violations, loaded_log)
    print(f"[done] single_voice_ok={single_voice_ok} report={OUT / 'convo_report.md'}", flush=True)
    return 0 if single_voice_ok else 1


def _stats(vals):
    vals = [v for v in vals if v is not None]
    if not vals:
        return "n/a"
    return (f"mean {statistics.mean(vals):.2f} · median {statistics.median(vals):.2f} · "
            f"min {min(vals):.2f} · max {max(vals):.2f}")


def write_report(path, rows, ok, violations, loaded_log):
    a = []
    a.append("# Single-voice TTS + local LLM convo benchmark\n")
    a.append(f"**Single-voice check:** {'PASS' if ok else 'FAIL'} "
             f"({len(loaded_log)} snapshots, violations: {len(violations)})\n")
    a.append("## Per-turn\n")
    a.append("| # | persona | TTS voice | LLM TTFT s | LLM total s | completion tok | tok/s | TTS synth s | voices loaded after | VRAM MB |")
    a.append("|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        tok = r["llm_completion_tokens"]
        tps = (tok / r["llm_total_s"]) if tok and r["llm_total_s"] else 0
        a.append(f"| {r['turn']} | {r['persona']} | {r['tts_voice']} | "
                 f"{(r['llm_ttft_s'] or 0):.2f} | {r['llm_total_s']:.2f} | {tok} | "
                 f"{tps:.1f} | {r['tts_synth_s']:.2f} | "
                 f"{','.join(r['voices_loaded_after']) or '—'} | {r['vram_mb_after']} |")
    a.append("\n## Aggregates\n")
    for label, subset in (("moonlight (qiqi)", [r for r in rows if r["persona"] == "moonlight"]),
                          ("zero_two", [r for r in rows if r["persona"] == "zero_two"]),
                          ("all", rows)):
        a.append(f"**{label}**")
        a.append(f"- LLM TTFT: {_stats([r['llm_ttft_s'] for r in subset])}")
        a.append(f"- LLM total: {_stats([r['llm_total_s'] for r in subset])}")
        a.append(f"- completion tokens: {_stats([r['llm_completion_tokens'] for r in subset])}")
        a.append(f"- TTS synth: {_stats([r['tts_synth_s'] for r in subset])}\n")
    a.append("## Voice-load trace\n")
    a.extend(f"- `{tag}`: {names}" for tag, names in loaded_log)
    a.append("\n## Transcript\n")
    for r in rows:
        a.append(f"**{r['turn']}. [{r['persona']}] user:** {r['user']}  ")
        a.append(f"**reply:** {r['reply']}\n")
    path.write_text("\n".join(a), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
