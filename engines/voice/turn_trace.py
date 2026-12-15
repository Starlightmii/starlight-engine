"""Per-turn latency marks (monotonic) for the voice pipeline.

One global trace per turn. The pipeline drops marks as the turn advances.
Every mark is ALSO appended to a shared JSONL file (default
~/.local/state/starlight/turns.jsonl, override with TURN_TRACE_PATH), one
record per stage, so a stalled stage is visible without reading the journal:

    wake                 wake accepted / barge-in starts a new turn
    last_voiced_sample   last gate-open (speech) chunk sent to the ASR service
    vad_endpoint         post-wake VAD fires end-of-speech (main._on_silence)
    input_commit         ServiceASRStream.finish() sends input.commit
    asr_final            transcript.final received (internal: transcript_final)
    llm_request_sent     voice loop starts the LLM request
    llm_first_token      first LLM content chunk
    llm_done             LLM stream finished
    speech_plan          TTS start: sentence plan is fixed (tts_start)
    tts_ready            first sentence synthesized and queued (tts_done_0)
    play_start           first queued audio reaches the playback coordinator
                         (proxy: tts_done_0 — server-side playback start is not
                         observable from here; see turn_timing.py notes)
    play_end             tts_wait_done saw the server playback go idle
    cancelled            turn aborted by barge-in (streaming llm_aborted)
    turn_done            end_turn(): the turn is over, summary logged

end_turn() logs one JSON line with relative marks and consecutive deltas and
writes the turn_done record, so "where did the turn's latency go" is
answerable from the journal or from the JSONL.

Enabled with ASR_TURN_TRACE (default 1). A mark is a dict store; a turn with
no marks (wake rejected, quiet audio) logs nothing. Barge-in starts a fresh
turn and clears the previous marks. Marks dropped outside an active turn
(e.g. a late tts_wait_done from a completed turn) are ignored.

Summary tool:

    python turn_trace.py summarize --last 20
"""
from __future__ import annotations

import argparse
from collections import OrderedDict
from copy import deepcopy
import json
import math
import logging
import os
import sys
import threading
import time

log = logging.getLogger("moonlight.turn_trace")

ENABLED = os.environ.get("ASR_TURN_TRACE", "1").strip().lower() not in (
    "0", "false", "no", "off")
DEBUG = os.environ.get("ASR_TURN_TRACE_DEBUG", "0").strip().lower() not in (
    "0", "false", "no", "off")

ORDER: tuple[str, ...] = (
    "wake",
    "last_voiced_sample",
    "vad_endpoint",
    "input_commit",
    "transcript_final",
    "llm_request_sent",
    "llm_first_token",
    "llm_done",
    "speech_plan",
    "tts_first_audio_out",
    "tts_ready",
    "play_start",
    "play_end",
    "cancelled",
)

# Internal mark name -> canonical stage name written to the JSONL.
STAGE_ALIAS: dict[str, str] = {"transcript_final": "asr_final"}

# The stages the directive wants visible per turn (summary flags what is
# missing, which is the whole point of the tool).
EXPECTED_STAGES: tuple[str, ...] = (
    "wake", "asr_final", "llm_done", "speech_plan", "tts_ready",
    "play_start", "play_end", "turn_done",
)

_lock = threading.Lock()
_marks: dict[str, float] = {}
_active = False
_turn_key = ""
_seq = 0
_last_voiced_written = None
_last_voiced_wall = None
VOICED_CHECKPOINT_S = 1.0


def _trace_path() -> str:
    p = os.environ.get("TURN_TRACE_PATH", "").strip()
    if p:
        return os.path.expanduser(p)
    state = os.environ.get("XDG_STATE_HOME", "").strip()
    base = state if state else os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "starlight", "turns.jsonl")


def _append_record(record: dict) -> None:
    """Append one JSONL record. Never raises into the pipeline."""
    try:
        path = _trace_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")
    except Exception:
        if DEBUG:
            log.warning("turn_trace write failed", exc_info=True)


def begin_turn(meta: "dict | None" = None) -> str:
    """Start a new turn (wake / barge-in). Clears any stale marks."""
    global _active, _turn_key, _seq, _last_voiced_written, _last_voiced_wall
    if not ENABLED:
        return ""
    with _lock:
        _marks.clear()
        _last_voiced_written = None
        _last_voiced_wall = None
        _seq += 1
        _active = True
        _turn_key = (meta or {}).get("turn_id") or f"p{os.getpid()}-{_seq}"
        key = _turn_key
    if DEBUG:
        log.info("BEGIN %s %s", key, threading.current_thread().name)
    return key


def _mark_record(key,name,mono,wall):
    return {"t":round(wall if wall is not None else time.time(),3),
            "mono":round(mono,6),"pid":os.getpid(),"turn":key,
            "stage":STAGE_ALIAS.get(name,name),"mark":name}


def mark(name: str, *, turn_key=None) -> "float | None":
    """Record a mark now (time.monotonic()). Later marks overwrite earlier
    ones with the same name, so 'last_voiced_sample' is the LAST one.
    Ignored when no turn is active (stray/late callbacks)."""
    global _marks, _last_voiced_written, _last_voiced_wall
    if not ENABLED:
        return None
    t = time.monotonic()
    wall = time.time()
    records=[]
    with _lock:
        if not _active or (turn_key is not None and turn_key != _turn_key):
            return None
        _marks[name] = t
        key = _turn_key
        if name=="last_voiced_sample":
            _last_voiced_wall=wall
            # Keep the exact sample timestamp in RAM, but checkpoint the
            # high-frequency marker at most once a second on disk.
            if _last_voiced_written is None or t-_last_voiced_written>=VOICED_CHECKPOINT_S:
                _last_voiced_written=t
                records.append(_mark_record(key,name,t,wall))
        else:
            if name in ("vad_endpoint","input_commit") and (pending:=_marks.get("last_voiced_sample")) is not None and pending!=_last_voiced_written:
                records.append(_mark_record(key,"last_voiced_sample",pending,_last_voiced_wall))
                _last_voiced_written=pending
            records.append(_mark_record(key,name,t,wall))
    for record in records:
        _append_record(record)
    if DEBUG:
        log.info("MARK %s %.3f %s", name, t, threading.current_thread().name)
    return t


def current_key() -> str:
    with _lock:
        return _turn_key if _active else ""

def snapshot() -> dict:
    with _lock:
        return dict(_marks)


def end_turn(extra: "dict | None" = None, *, turn_key=None) -> "dict | None":
    """Emit and clear the turn trace. Returns the logged payload."""
    global _active
    if not ENABLED:
        return None
    with _lock:
        if not _active or (turn_key is not None and turn_key != _turn_key):
            return None
        marks = dict(_marks)
        _active = False
        key = _turn_key
        pending=marks.get("last_voiced_sample")
        final_voiced=(_mark_record(key,"last_voiced_sample",pending,_last_voiced_wall)
                      if pending is not None and pending!=_last_voiced_written else None)
        _marks.clear()
    if final_voiced is not None:
        _append_record(final_voiced)
    present = [(n, marks[n]) for n in ORDER if n in marks]
    if not present:
        return None
    base = present[0][1]
    payload = {
        "evt": "turn_trace",
        "turn": key,
        "marks_ms": {n: round((t - base) * 1000, 1) for n, t in present},
        "stages_ms": {
            f"{present[i][0]}->{present[i + 1][0]}":
                round((present[i + 1][1] - present[i][1]) * 1000, 1)
            for i in range(len(present) - 1)
        },
    }
    if extra:
        payload.update(extra)
    _append_record({
        "t": round(time.time(), 3),
        "mono": round(time.monotonic(), 6),
        "pid": os.getpid(),
        "turn": key,
        "stage": "turn_done",
        "marks_ms": payload["marks_ms"],
    })
    log.info(json.dumps(payload))
    return payload


_summary_cache = OrderedDict()
_summary_lock = threading.Lock()

def _file_identity(st):
    return st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns

def summarize(path: "str | None" = None, last: int = 20,
              warn_ms: float = 5000.0) -> list[dict]:
    """Group the JSONL by turn and report per-stage offsets.

    Returns one dict per turn (most recent `last` turns):
      {"turn", "stages_ms", "present", "missing", "stalls" or None}
    `stalls` names consecutive-stage gaps larger than warn_ms.
    """
    if last<=0:
        return []
    path = os.path.abspath(path or _trace_path())
    try:
        identity=_file_identity(os.stat(path))
    except FileNotFoundError:
        return []
    cache_key=(path,last,warn_ms)
    if last<=200:
        with _summary_lock:
            cached=_summary_cache.get(cache_key)
            if cached and cached[0]==identity:
                _summary_cache.move_to_end(cache_key)
                return deepcopy(cached[1])
    turns: dict[str, dict] = {}
    order: list[str] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec,dict):
                    continue
                key = rec.get("turn") or "?"
                stage=rec.get("stage")
                mono=rec.get("mono") or 0.0
                if (not isinstance(key,str) or not isinstance(stage,str)
                        or type(mono) not in (int,float) or not math.isfinite(mono)):
                    continue
                if key not in turns:
                    turns[key] = {"t0": rec.get("mono") or 0.0, "stages": {}}
                    order.append(key)
                turns[key]["stages"][rec.get("stage")] = rec.get("mono") or 0.0
                turns[key]["last"] = rec.get("t")
    except FileNotFoundError:
        return []
    out = []
    for key in order[-max(0, last):]:
        rec = turns[key]
        t0 = rec["t0"]
        stages_ms = {s: round((t - t0) * 1000, 1)
                     for s, t in rec["stages"].items()}
        present = [s for s in EXPECTED_STAGES if s in rec["stages"]]
        missing = [s for s in EXPECTED_STAGES if s not in rec["stages"]]
        stalls = []
        canonical_order=tuple(STAGE_ALIAS.get(s,s) for s in ORDER)
        seq = [(s, rec["stages"][s]) for s in canonical_order if s in rec["stages"]]
        if seq and seq[0][0] != "wake" and "wake" in rec["stages"]:
            seq.insert(0, ("wake", rec["stages"]["wake"]))
        for i in range(len(seq) - 1):
            gap = (seq[i + 1][1] - seq[i][1]) * 1000
            if gap > warn_ms:
                stalls.append(f"{seq[i][0]}->{seq[i + 1][0]} {gap:.0f}ms")
        out.append({
            "turn": key,
            "at": rec.get("last"),
            "stages_ms": stages_ms,
            "present": present,
            "missing": missing,
            "stalls": stalls or None,
        })
    if last<=200:
        # Publish only a stable complete scan. A concurrently appended
        # trace invalidates the sample; never cache a partially read file.
        try:
            unchanged=_file_identity(os.stat(path))==identity
        except OSError:
            unchanged=False
        if unchanged:
            with _summary_lock:
                _summary_cache[cache_key]=(identity,deepcopy(out))
                _summary_cache.move_to_end(cache_key)
                while len(_summary_cache)>8:
                    _summary_cache.popitem(last=False)
    return out


def _main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="Turn trace tools")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("summarize", help="group turns.jsonl by turn")
    s.add_argument("--path", default=None)
    s.add_argument("--last", type=int, default=20)
    s.add_argument("--warn-ms", type=float, default=5000.0)
    s.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    turns = summarize(path=args.path, last=args.last, warn_ms=args.warn_ms)
    if args.json:
        print(json.dumps(turns, indent=2))
        return 0
    if not turns:
        print(f"no turns in {args.path or _trace_path()}")
        return 1
    for tr in turns:
        line = " ".join(f"{st}@{ms:.0f}" for st, ms in tr["stages_ms"].items()
                        if st != "turn_done")
        print(f"{tr['turn']:>14}  {line}")
        if tr["missing"]:
            print(f"{'':>14}  missing: {', '.join(tr['missing'])}")
        if tr["stalls"]:
            print(f"{'':>14}  stalls : {', '.join(tr['stalls'])}")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
