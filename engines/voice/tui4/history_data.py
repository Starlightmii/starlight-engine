"""Session history — the conversation log plus the turn trace, read-only.

The conversation log has the words but no latency; the turn trace has the
timing but only for the last few days. This module joins them honestly:
a session's p50/p95 is computed from traced turns that can be matched to
a logged turn, and anything unmeasured stays ``None`` (the UI prints
``—``). Barge-ins are not persisted by the engine yet, so they are never
invented here.
"""
from __future__ import annotations

import bisect
import json
import math
import os
import time
from datetime import date, timedelta

CONV_LOG = os.path.expanduser(
    "~/.hermes/moonlight-voice/conversations.jsonl")
HISTORY_DIR = os.path.expanduser("~/.local/state/starlight/tui/history")

DAYS = 7
GAP_S = 3600
MATCH_S = 90.0
MAX_LAT_MS = 60_000.0

_TRACE_CACHE: dict[str, tuple[tuple[int, ...], dict[str, dict]]] = {}


def default_trace_path() -> str:
    """The engine's turn-trace path (honours TURN_TRACE_PATH)."""
    try:
        from engines.voice.turn_trace import _trace_path
        return _trace_path()
    except Exception:
        state = os.environ.get("XDG_STATE_HOME", "").strip()
        base = state or os.path.expanduser("~/.local/state")
        return os.path.join(base, "starlight", "turns.jsonl")


def _f(v, default: float = 0.0) -> float:
    try:
        out = float(v)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _s(v) -> str:
    return v.strip() if isinstance(v, str) else ""


def _hhmm(ts: float) -> str:
    try:
        return time.strftime("%H:%M", time.localtime(ts))
    except (ValueError, OSError):
        return "—"


def _fmt_ms(ms: float | None) -> str:
    if ms is None:
        return "—"
    return f"{ms:.0f} ms" if ms < 1000 else f"{ms / 1000:.1f} s"


def percentile(vals: list[float], pct: float) -> float | None:
    """Nearest-rank percentile (the kit's p95 is a rank, not an average)."""
    if not vals:
        return None
    ordered = sorted(vals)
    k = max(0, min(len(ordered) - 1,
                   math.ceil(pct / 100.0 * len(ordered)) - 1))
    return ordered[k]


# ── read ────────────────────────────────────────────────────────────
def read_turns(path: str | None = None) -> list[dict]:
    """Logged exchanges, oldest first. Missing file -> []."""
    rows: list[dict] = []
    try:
        with open(path or CONV_LOG, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                ts = _f(d.get("ts"))
                user = _s(d.get("user"))
                if ts <= 0 or not user:
                    continue
                meta = d.get("meta") or {}
                rows.append({
                    "ts": ts,
                    "persona": _s(d.get("persona")),
                    "user": user,
                    "assistant": _s(d.get("assistant")),
                    "path": _s(meta.get("path")) if isinstance(meta, dict) else "",
                })
    except (OSError, UnicodeError):
        return []
    rows.sort(key=lambda r: r["ts"])
    return rows


def read_traces(path: str | None = None) -> dict[str, dict]:
    """turn id -> {end, marks}; cached by file identity."""
    p = path or default_trace_path()
    try:
        st = os.stat(p)
    except OSError:
        return {}
    key = (st.st_dev,st.st_ino,st.st_mtime_ns,st.st_ctime_ns,st.st_size)
    hit = _TRACE_CACHE.get(p)
    if hit and hit[0] == key:
        return hit[1]
    turns: dict[str, dict] = {}
    try:
        with open(p, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(d,dict) or d.get("stage") != "turn_done":
                    continue
                marks = d.get("marks_ms") or {}
                if not isinstance(marks, dict):
                    continue
                key_t = str(d.get("turn") or "")
                if not key_t:
                    continue
                turns[key_t] = {
                    "turn": key_t,
                    "end": _f(d.get("t")),
                    "marks": marks,
                }
    except (OSError, UnicodeError):
        return {}
    try:
        current=os.stat(p)
        if (current.st_dev,current.st_ino,current.st_mtime_ns,current.st_ctime_ns,current.st_size)==key:
            _TRACE_CACHE[p] = (key, turns)
            while len(_TRACE_CACHE)>4:
                _TRACE_CACHE.pop(next(iter(_TRACE_CACHE)))
    except OSError:
        pass
    return turns


def traced_latency(tr: dict) -> float | None:
    """Speech end -> reply audio ready, from one turn_done record."""
    marks = tr.get("marks") or {}
    a = marks.get("vad_endpoint")
    b = marks.get("tts_ready")
    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
        return None
    ms = float(b) - float(a)
    if not (0.0 < ms <= MAX_LAT_MS):
        return None
    return ms


def match_latencies(turns: list[dict], traces: dict[str, dict]) -> dict[int, float]:
    """Index into `turns` -> latency ms.

    The trace's turn_done and the conversation record are written at the
    end of the same turn, so the nearest neighbour is the match. Greedy
    on the smallest delta keeps two close turns from sharing one trace.
    """
    cands = []
    for tr in traces.values():
        ms = traced_latency(tr)
        end = tr.get("end")
        if ms is not None and isinstance(end, (int, float)) and end > 0:
            cands.append((end, ms, str(tr.get("turn") or "")))
    if not cands or not turns:
        return {}
    stamps = [t["ts"] for t in turns]
    pairs = []
    for end, ms, key in cands:
        i = bisect.bisect_left(stamps, end)
        for j in {max(0, i - 1), min(len(turns) - 1, i)}:
            delta = abs(stamps[j] - end)
            if delta <= MATCH_S:
                pairs.append((delta, j, key, ms))
    pairs.sort()
    out: dict[int, float] = {}
    used_traces: set[str] = set()
    for _delta, index, key, ms in pairs:
        if index in out or key in used_traces:
            continue
        out[index] = ms
        used_traces.add(key)
    return out


# ── build ───────────────────────────────────────────────────────────
def _day_parts(ts: float, now: float) -> tuple[str, str, str]:
    """(group label, detail word, search word) for a session start."""
    try:
        d = date.fromtimestamp(ts)
        today = date.fromtimestamp(now)
    except (ValueError, OSError):
        return ("", "—", "—")
    stamp = time.strftime("%a %d %b", time.localtime(ts)).lower()
    if d == today:
        return (f"today · {stamp}", "Today", "today")
    if d == today - timedelta(days=1):
        return (f"yesterday · {stamp}", "Yesterday", "yesterday")
    return (stamp, time.strftime("%a %d %b", time.localtime(ts)), stamp.split()[0])


def _span(a: float, b: float) -> str:
    text = f"{_hhmm(a)}–{_hhmm(b)}"
    try:
        if date.fromtimestamp(a) != date.fromtimestamp(b):
            text += " (+1d)"
    except (ValueError, OSError):
        pass
    return text


def _rows(turns: list[dict]) -> list[tuple[str, str, str]]:
    rows: list[tuple[str, str, str]] = []
    prev_persona = ""
    for t in turns:
        at = _hhmm(t["ts"])
        persona = t.get("persona") or ""
        if prev_persona and persona and persona != prev_persona:
            rows.append((at, "sys", f"persona → {persona}"))
        if persona:
            prev_persona = persona
        rows.append((at, "you", t["user"]))
        if t["assistant"]:
            rows.append((at, "her", t["assistant"]))
        else:
            path = t.get("path") or ""
            note = f"{path} · no reply" if path else "no reply"
            rows.append((at, "sys", note))
    return rows


def build_sessions(turns: list[dict], traces: dict[str, dict] | None = None,
                   now: float | None = None, days: int = DAYS,
                   gap_s: float = GAP_S) -> dict:
    """Group recent turns into sessions; newest first.

    Returns {"groups", "sessions", "count", "n_lat", "trace_since", "days"}.
    Every latency is measured; `None` means the trace cannot answer.
    """
    now = time.time() if now is None else float(now)
    cutoff = now - max(1, days) * 86400
    recent = [t for t in turns if cutoff <= t["ts"] <= now + 3600]
    recent.sort(key=lambda t: t["ts"])
    if not recent:
        return {"groups": [], "sessions": [], "count": 0, "n_lat": 0,
                "trace_since": _trace_since(traces), "days": days}

    lat_by_turn = match_latencies(recent, traces or {})
    buckets: list[list[int]] = []
    for i, t in enumerate(recent):
        if not buckets or t["ts"] - recent[buckets[-1][-1]]["ts"] > gap_s:
            buckets.append([i])
        else:
            buckets[-1].append(i)

    sessions: list[dict] = []
    for indexes in reversed(buckets):
        bucket = [recent[i] for i in indexes]
        start, end = bucket[0]["ts"], bucket[-1]["ts"]
        lats = [lat_by_turn[i] for i in indexes if i in lat_by_turn]
        label, title_day, short = _day_parts(start, now)
        first = next((t["user"] for t in bucket if t["user"]), "")
        sessions.append({
            "start": start,
            "end": end,
            "day": label,
            "day_short": short,
            "title": f"{title_day} {_span(start, end)}",
            "span": _span(start, end),
            "mins": max(1, math.ceil((end - start) / 60.0)),
            "turns": len(bucket),
            "first": first,
            "lats": [round(x) for x in lats],
            "p50": percentile(lats, 50),
            "p95": percentile(lats, 95),
            "n": len(lats),
            "barge_ins": None,
            "rows": _rows(bucket),
        })

    groups: list[tuple[str, list[dict]]] = []
    for s in sessions:
        if groups and groups[-1][0] == s["day"]:
            groups[-1][1].append(s)
        else:
            groups.append((s["day"], [s]))
    return {"groups": groups, "sessions": sessions, "count": len(sessions),
            "n_lat": sum(s["n"] for s in sessions),
            "trace_since": _trace_since(traces), "days": days}


def _trace_since(traces: dict[str, dict] | None) -> float | None:
    ends = [tr["end"] for tr in (traces or {}).values()
            if isinstance(tr.get("end"), (int, float)) and tr["end"] > 0]
    return min(ends) if ends else None


def load(now: float | None = None, conv_path: str | None = None,
         trace_path: str | None = None) -> dict:
    """Read both files and build the view model."""
    turns = read_turns(conv_path)
    traces = read_traces(trace_path or default_trace_path())
    return build_sessions(turns, traces, now=now)


# ── search / copy / export ──────────────────────────────────────────
def search_results(sessions: list[dict], query: str,
                   only_her: bool = False, limit: int = 200) -> dict:
    """Case-insensitive substring search over both speakers."""
    q = query.strip()
    if not q:
        return {"results": [], "total": 0, "sessions": 0, "query": q}
    needle = q.casefold()
    total = 0
    hit_sessions: set[int] = set()
    rows = []
    for si, s in enumerate(sessions):
        turn_no = 0
        for ri, (at, who, text) in enumerate(s["rows"]):
            if who == "sys":
                continue
            if who == "you":
                turn_no += 1
            if only_her and who != "her":
                continue
            if needle not in text.casefold():
                continue
            total += 1
            hit_sessions.add(si)
            rows.append({
                "session": si,
                "row": ri,
                "turn": turn_no,
                "when": f"{s['day_short']} {at}",
                "label": f"{s['day_short']} {s['span']} · turn {turn_no}",
                "who": who,
                "text": text,
            })
    rows.sort(key=lambda r: (r["session"], -r["turn"], r["who"] == "her"))
    capped = rows[:max(1, limit)]
    return {"results": capped, "total": total,
            "sessions": len(hit_sessions), "query": q}


def _head_line(session: dict) -> str:
    return (f"turns {session['turns']} · p50 {_fmt_ms(session['p50'])} · "
            f"p95 {_fmt_ms(session['p95'])} · barge-ins —")


def session_text(session: dict) -> str:
    lines = [session["title"], _head_line(session), ""]
    for at, who, text in session["rows"]:
        lines.append(f"{at}  {who:<4}  {text}")
    return "\n".join(lines)


def session_markdown(session: dict) -> str:
    lines = [f"# Starlight · {session['title']}", "",
             _head_line(session), ""]
    if session["n"]:
        lines.append(f"> latency: speech end → reply ready · "
                     f"n {session['n']}")
    else:
        lines.append("> latency: no traced turns in this session")
    lines.append("> barge-ins: not recorded by the engine yet")
    lines.append("")
    for at, who, text in session["rows"]:
        if who == "sys":
            lines.append(f"- `{at}` *{text}*")
        else:
            lines.append(f"- `{at}` **{who}** — {text}")
    return "\n".join(lines) + "\n"


def export_session(session: dict, directory: str | None = None) -> str:
    """Write the selected session as Markdown; returns the path."""
    folder = directory or HISTORY_DIR
    os.makedirs(folder, exist_ok=True)
    name = time.strftime("%Y%m%d-%H%M",
                         time.localtime(session["start"])) + ".md"
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(session_markdown(session))
    return path


# ── frozen golden fixture (kit gallery3 SESSIONS / ROWS) ────────────
def demo_sessions(now: float) -> dict:
    """The kit's five-session pose, anchored to the frozen instant.

    Barge-ins stay `—` and no barge-in row is drawn: the engine does not
    persist them, and a golden must not promise what live code cannot
    show.
    """
    today = time.localtime(now)
    base = time.mktime((today.tm_year, today.tm_mon, today.tm_mday,
                        0, 0, 0, 0, 0, -1))
    yday = base - 86400

    def at(day0: float, hh: int, mm: int) -> float:
        return day0 + hh * 3600 + mm * 60

    spec = [
        ("today", at(base, 8, 31), at(base, 8, 56), 25, 14, 1140, 2600,
         [980, 1040, 1100, 1140, 1180, 1220, 1280, 1320, 1380, 1420, 1480,
          1540, 2500, 2600],
         "say it again. i like how you sound"),
        ("today", at(base, 7, 2), at(base, 7, 9), 7, 5, 980, 1400,
         [900, 940, 980, 1040, 1400],
         "what's the weather like in jaipur"),
        ("today", at(base, 0, 12), at(base, 1, 40), 88, 46, 1320, 2900,
         [1150, 1200, 1250, 1300, 1320, 1380, 1440, 2900],
         "help me name the tts service"),
        ("yesterday", at(yday, 22, 18), at(yday, 23, 5), 47, 31, 1210, 2700,
         [1080, 1120, 1180, 1210, 1260, 1310, 2700],
         "read my notes from the asr report"),
        ("yesterday", at(yday, 19, 40), at(yday, 19, 52), 12, 8, 2410, 3100,
         [2100, 2250, 2360, 2410, 2500, 2620, 2900, 3100],
         "why do you sound different today"),
    ]
    replies = {
        0: [
            ("08:31", "you", "moonlight, are you awake?"),
            ("08:31", "her", "For you? Always. Mostly. What do you need?"),
            ("08:33", "you", "can you remind me what we fixed in the tts "
                             "yesterday"),
            ("08:33", "her", "The tail drop — the last word was getting "
                             "cut. We added a silence limiter and split "
                             "run-on sentences."),
            ("08:41", "you", "okay okay. say it again. i like how you sound"),
            ("08:41", "her", "Fine — but only because you asked nicely. "
                             "I like how you sound too, darling."),
            ("08:52", "sys", "persona → zero_two"),
            ("08:55", "you", "goodnight, or, good morning i guess"),
        ],
        1: [
            ("07:02", "you", "what's the weather like in jaipur"),
            ("07:02", "her", "Warm and clear — 31°, light wind. Want the "
                             "evening too?"),
        ],
        2: [
            ("00:12", "you", "help me name the tts service"),
            ("00:12", "her", "Name it something she'd say. Not a product."),
        ],
        3: [
            ("22:18", "you", "read my notes from the asr report"),
            ("22:18", "her", "I did. The tail drop is the only real defect."),
        ],
        4: [
            ("19:40", "you", "why do you sound different today"),
            ("19:40", "her", "New voice weights. I'm still me."),
        ],
    }

    sessions = []
    for i, (day, start, end, mins, turns_n, p50, p95, lats, first) in enumerate(spec):
        label, title_day, short = _day_parts(start, now)
        sessions.append({
            "start": start,
            "end": end,
            "day": label,
            "day_short": short,
            "title": f"{title_day} {_span(start, end)}",
            "span": _span(start, end),
            "mins": mins,
            "turns": turns_n,
            "first": first,
            "lats": lats,
            "p50": p50,
            "p95": p95,
            "n": len(lats),
            "barge_ins": None,
            "rows": replies[i],
        })
    groups: list[tuple[str, list[dict]]] = []
    for s in sessions:
        if groups and groups[-1][0] == s["day"]:
            groups[-1][1].append(s)
        else:
            groups.append((s["day"], [s]))
    return {"groups": groups, "sessions": sessions, "count": len(sessions),
            "n_lat": sum(s["n"] for s in sessions),
            "trace_since": now - 3 * 86400, "days": DAYS}
