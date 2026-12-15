#!/usr/bin/env python3
"""Real-time-paced WebSocket bench for the starlight-asr service (P1 tooling).

Streams a fixture WAV at 1.0x real time in 20 ms frames, sends input.commit at
the fixture's precomputed last voiced sample (NN_slug.json from
tools/record_fixtures.py annotate), and records:
  first_partial_ms_from_onset   onset (VAD json) -> first transcript.partial
  first_partial_ms_from_first_byte
  commit_to_final_ms            input.commit -> transcript.final
  WER + vocab-term hit rate     via asr_service.textnorm (needs NN_slug.txt)

Usage (moonlight-v2 venv: websockets + soundfile + numpy):
  /opt/starlight-venvs/moonlight-v2/bin/python tools/asr_stream_bench.py pankaj-20s
  ... tools/asr_stream_bench.py 06 --runs 5 --json /tmp/opencode/bench_06.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "tests" / "asr_fixtures"
sys.path.insert(0, str(ROOT / "engines"))

from asr_service import textnorm as T  # noqa: E402

WS_URL = os.environ.get("ASR_SERVICE_WS_URL", "ws://127.0.0.1:8780/v1/asr/stream")
SAMPLE_RATE = 16000


def _resolve_fixture(name: str) -> Path:
    p = Path(name)
    if p.suffix == ".wav" and p.exists():
        return p
    for candidate in sorted(FIXTURE_DIR.glob("*.wav")):
        if candidate.stem == name or candidate.stem.startswith(f"{name}_"):
            return candidate
    raise SystemExit(f"fixture {name!r} not found in {FIXTURE_DIR}")


def _load_fixture(wav: Path) -> tuple[np.ndarray, dict, str | None]:
    audio, sr = sf.read(str(wav), dtype="float32", always_2d=False)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if sr != SAMPLE_RATE:
        raise SystemExit(f"{wav.name}: {sr} Hz, expected {SAMPLE_RATE}")
    json_path = wav.with_suffix(".json")
    if not json_path.exists():
        raise SystemExit(f"{wav.name}: missing {json_path.name} — run "
                         "tools/record_fixtures.py annotate first")
    meta = json.loads(json_path.read_text())
    if meta.get("onset_ms") is None:
        raise SystemExit(f"{wav.name}: VAD found no speech (onset_ms null)")
    txt_path = wav.with_suffix(".txt")
    if txt_path.exists():
        ref = txt_path.read_text(encoding="utf-8").strip()
    elif wav.with_suffix(".txt.draft").exists():
        print(f"note: {wav.stem}.txt missing — scoring disabled (only .txt.draft exists)")
        ref = None
    else:
        ref = None
    return audio, meta, ref


def _pct(values: list[float], q: float) -> float:
    return float(np.percentile(values, q)) if values else float("nan")


async def _run_once(audio: np.ndarray, meta: dict, ref: str | None,
                    frame_ms: float, verbose: bool) -> dict:
    import websockets

    frame_samples = int(SAMPLE_RATE * frame_ms / 1000)
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
    frames = [pcm[i:i + frame_samples * 2]
              for i in range(0, len(pcm) - frame_samples * 2 + 1, frame_samples * 2)]
    frame_dt = frame_ms / 1000.0
    commit_at_s = meta["last_voiced_ms"] / 1000.0

    vocab = [v.strip() for v in os.environ.get("ASR_VOCABULARY", "").split(",") if v.strip()]
    result: dict = {"frame_ms": frame_ms}
    async with websockets.connect(WS_URL, max_size=10_000_000, open_timeout=5) as ws:
        await ws.send(json.dumps({
            "type": "session.start",
            "audio": {"encoding": "pcm_s16le", "sample_rate": SAMPLE_RATE, "channels": 1},
            "vocabulary": vocab,
            "client": "asr-stream-bench",
        }))
        recv_task = asyncio.create_task(_receive(ws, result))
        onset_s = meta["onset_ms"] / 1000.0
        t0 = time.monotonic()
        sent = 0
        onset_sent = False
        for i, frame in enumerate(frames):
            frame_start = i * frame_dt
            if frame_start >= commit_at_s:
                break
            delay = t0 + frame_start - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            await ws.send(frame)
            sent += 1
            if not onset_sent and onset_s < frame_start + frame_dt:
                offset_ms = max(0.0, (time.monotonic() - (t0 + onset_s)) * 1000)
                await ws.send(json.dumps({"type": "input.onset",
                                          "offset_ms": round(offset_ms, 1)}))
                onset_sent = True
        t_commit = time.monotonic()
        await ws.send(json.dumps({"type": "input.commit"}))
        try:
            await asyncio.wait_for(recv_task, timeout=15)
        except asyncio.TimeoutError:
            recv_task.cancel()
            result["error"] = "timeout waiting for transcript.final"
        t_done = time.monotonic()
        try:
            await ws.send(json.dumps({"type": "session.close"}))
        except Exception:
            pass

    result["frames_sent"] = sent
    result["audio_s"] = meta["last_voiced_ms"] / 1000.0
    result["pace_ratio"] = round((t_commit - t0) / commit_at_s, 3) if commit_at_s else None
    result["first_partial_ms_from_first_byte"] = (
        round((result["t_first_partial"] - t0) * 1000, 1) if "t_first_partial" in result else None)
    result["first_partial_ms_from_onset"] = (
        round((result["t_first_partial"] - t0 - onset_s) * 1000, 1) if "t_first_partial" in result else None)
    result["commit_to_final_ms"] = (
        round((result["t_final"] - t_commit) * 1000, 1) if "t_final" in result else None)
    result["total_stream_ms"] = round((t_done - t0) * 1000)
    for key in ("t_first_partial", "t_final"):
        result.pop(key, None)
    if ref is not None and result.get("final_text") is not None:
        wr = T.wer_report(ref, result["final_text"])
        tr = T.term_hit_rate(ref, result["final_text"])
        result["wer"] = wr["wer"]
        result["wer_detail"] = wr
        result["term_rate"] = tr["rate"]
        result["term_missing"] = tr["missing"]
    if verbose:
        print("   " + json.dumps({k: v for k, v in result.items()
                                  if k not in ("wer_detail", "partials")}, default=str))
    return result


async def _receive(ws, result: dict) -> None:
    partials = []
    while True:
        msg = await ws.recv()
        if isinstance(msg, bytes):
            continue
        try:
            d = json.loads(msg)
        except Exception:
            continue
        mtype = d.get("type")
        if mtype == "transcript.partial":
            text = " ".join(x for x in (d.get("committed", ""), d.get("provisional", "")) if x)
            if text:
                partials.append(text)
                if "t_first_partial" not in result:
                    result["t_first_partial"] = time.monotonic()
        elif mtype == "transcript.final":
            result["t_final"] = time.monotonic()
            result["final_text"] = d.get("text", "")
            result["partials"] = partials
            return
        elif mtype == "error":
            result["error"] = f"{d.get('code')}: {d.get('message')}"
            return


def _summary(results: list[dict], ref: str | None) -> dict:
    def col(key):
        return [r[key] for r in results if r.get(key) is not None]

    fp_onset = col("first_partial_ms_from_onset")
    fp_first = col("first_partial_ms_from_first_byte")
    c2f = col("commit_to_final_ms")
    wers = col("wer")
    terms = col("term_rate")
    return {
        "runs": len(results),
        "first_partial_from_onset_ms": {
            "p50": _pct(fp_onset, 50), "p95": _pct(fp_onset, 95),
            "min": min(fp_onset) if fp_onset else None,
            "max": max(fp_onset) if fp_onset else None},
        "first_partial_from_first_byte_ms": {
            "p50": _pct(fp_first, 50), "p95": _pct(fp_first, 95)},
        "commit_to_final_ms": {
            "p50": _pct(c2f, 50), "p95": _pct(c2f, 95),
            "min": min(c2f) if c2f else None, "max": max(c2f) if c2f else None},
        "wer": {"mean": float(np.mean(wers)) if wers else None,
                "runs_scored": len(wers)},
        "term_hit_rate": float(np.mean(terms)) if terms else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("fixture", help="fixture id/name (e.g. 06, pankaj-20s) or WAV path")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--frame-ms", type=float, default=20.0)
    parser.add_argument("--label", default=None, help="config label for the report")
    parser.add_argument("--json", default=None, help="write full results to this path")
    parser.add_argument("--ref", default=None,
                        help="score against this reference txt (e.g. a .txt.draft)")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    wav = _resolve_fixture(args.fixture)
    audio, meta, ref = _load_fixture(wav)
    if args.ref:
        ref = Path(args.ref).read_text(encoding="utf-8").strip()
        print(f"note: scoring against --ref {args.ref} (not the fixture .txt)")
    label = args.label or wav.stem
    print(f"bench {label}: {wav.name}  {len(audio) / SAMPLE_RATE:.2f}s  "
          f"onset={meta['onset_ms']}ms  last_voiced={meta['last_voiced_ms']}ms  "
          f"commit_at={meta['last_voiced_ms'] / 1000:.2f}s  frame={args.frame_ms:.0f}ms  "
          f"runs={args.runs}")

    results = []
    for run in range(1, args.runs + 1):
        r = asyncio.run(_run_once(audio, meta, ref, args.frame_ms, args.verbose))
        r["run"] = run
        results.append(r)
        line = (f"  run {run}: onset->partial {r['first_partial_ms_from_onset']} ms | "
                f"byte->partial {r['first_partial_ms_from_first_byte']} ms | "
                f"commit->final {r['commit_to_final_ms']} ms | "
                f"partials {len(r.get('partials', []))}")
        if "wer" in r:
            line += f" | WER {r['wer'] * 100:.1f}%"
        if "error" in r:
            line += f" | ERROR {r['error']}"
        if "final_text" in r:
            line += f"\n           final: {r['final_text'][:100]}"
        print(line)
        time.sleep(1.0)

    summary = _summary(results, ref)
    print(f"\nsummary [{label}]")
    print(f"  first_partial from onset  p50/p95: "
          f"{summary['first_partial_from_onset_ms']['p50']:.0f} / "
          f"{summary['first_partial_from_onset_ms']['p95']:.0f} ms")
    print(f"  first_partial from 1st byte p50/p95: "
          f"{summary['first_partial_from_first_byte_ms']['p50']:.0f} / "
          f"{summary['first_partial_from_first_byte_ms']['p95']:.0f} ms")
    print(f"  commit_to_final           p50/p95: "
          f"{summary['commit_to_final_ms']['p50']:.0f} / "
          f"{summary['commit_to_final_ms']['p95']:.0f} ms")
    if summary["wer"]["mean"] is not None:
        line = (f"  WER mean: {summary['wer']['mean'] * 100:.2f}% "
                f"({summary['wer']['runs_scored']} scored)")
        if summary["term_hit_rate"] is not None:
            line += f"  term hit rate: {summary['term_hit_rate'] * 100:.0f}%"
        print(line)

    if args.json:
        Path(args.json).write_text(json.dumps(
            {"label": label, "fixture": wav.name, "meta": meta,
             "results": results, "summary": summary}, indent=2) + "\n")
        print(f"wrote {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
