#!/usr/bin/env python3
"""Sequential, local-only, reproducible Chat Completions A/B benchmark."""
from __future__ import annotations

import argparse
import collections
import dataclasses
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import statistics
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

SYSTEM = "Answer the current request. Follow its output format exactly. Do not add explanation."
SEED = 61703
TOKEN_LIMIT = 128
WIRE_LIMIT = 1024 * 1024

# No reference is executed or given to the model. Code cases ask for exact
# observable output, rather than running model-authored code.
CASES = (
    ("g01", "knowledge", "Which of these countries uses the yen? A Japan; B Chile; C India; D Sweden. Reply with one letter only.", "A"),
    ("g02", "knowledge", "Which is a unit of electrical resistance? A watt; B volt; C ohm; D tesla. Reply with one letter only.", "C"),
    ("g03", "knowledge", "Which gas contributes the largest share of Earth's dry atmosphere? A oxygen; B nitrogen; C carbon dioxide; D argon. Reply with one letter only.", "B"),
    ("g04", "knowledge", "Which planet has the shortest orbital period around the Sun? A Mars; B Venus; C Earth; D Mercury. Reply with one letter only.", "D"),
    ("g05", "knowledge", "Which city is the capital of New Zealand? A Auckland; B Wellington; C Hamilton; D Christchurch. Reply with one letter only.", "B"),
    ("g06", "knowledge", "Which of these stores records in relations (tables)? A JPEG; B HTTP; C relational database; D NFC tag format. Reply with one letter only.", "C"),
    ("r01", "reasoning", "A box has 18 pens. Remove one third of them and then add 5. How many are there? Reply with the integer only.", "17"),
    ("r02", "reasoning", "Eva is ahead of Leo; Noor is behind Leo; Mia is ahead of Eva. Who is second? Reply with the name only.", "Eva"),
    ("r03", "reasoning", "A train leaves at 23:45 and travels for 1 hour 35 minutes. What is its arrival time in 24-hour HH:MM? Reply with the time only.", "01:20"),
    ("r04", "reasoning", "Choose exactly two distinct numbers from 7, 4, 9, 11 whose sum is 15. Reply in ascending order separated by a single comma and no spaces.", "4,11"),
    ("r05", "reasoning", "A fenced rectangular garden has perimeter 34 m and width 7 m. Give its area as an integer only, without units.", "70"),
    ("r06", "reasoning", "Five labels are CAT, COT, CUT, CAR, BAT. Select those that start with C and end in T; sort descending in ASCII order; reply with comma-separated labels, no spaces.", "CUT,COT,CAT"),
    ("p01", "code-prediction", "Python 3: what exact text does print(','.join(sorted(set(['b','a','b','c'])))) print? No quotes, newline ignored.", "a,b,c"),
    ("p02", "code-prediction", "Python 3: what exact text does print(sum(i*i for i in range(2,6,2))) print? Reply with the integer only.", "20"),
    ("p03", "code-prediction", "JavaScript: what exact text does console.log([3,1,4].filter(n=>n>2).map(n=>n*2).join(':')) print? No quotes.", "6:8"),
    ("p04", "code-prediction", "Python 3: what exact text does print('star'[1:4:2]) print? No quotes.", "tr"),
    ("p05", "code-prediction", "Python 3: what exact text does print(len({True,1,1.0,2})) print? Reply with the integer only.", "2"),
    ("p06", "code-prediction", "SQL: an inventory table has quantity rows 3, NULL, and 5. What integer does SELECT COUNT(quantity) FROM inventory return? Integer only.", "2"),
    ("d01", "long-format", "Sort these words ascending in ASCII order, then give each as name:length separated by comma and one space, no heading: silver, cloud, planet, chasm, amber, iris, frost, apollo, nova, pine, birch, elm.", "amber:5, apollo:6, birch:5, chasm:5, cloud:5, elm:3, frost:5, iris:4, nova:4, pine:4, planet:6, silver:6"),
    ("d02", "long-format", "For n = 1 through 12 inclusive, print each n and its square as n=square. Join results in ascending n with comma and one space. No other text.", "1=1, 2=4, 3=9, 4=16, 5=25, 6=36, 7=49, 8=64, 9=81, 10=100, 11=121, 12=144"),
    ("d03", "long-format", "Give the exact output of Python 3: print(', '.join(f'{ch}={ord(ch)-96}' for ch in 'starlightengine')). Keep repeats in order. No label.", "s=19, t=20, a=1, r=18, l=12, i=9, g=7, h=8, t=20, e=5, n=14, g=7, i=9, n=14, e=5"),
)

TOOLS = (
    {"type": "function", "function": {
        "name": "stock_lookup", "description": "Read only: look up a fictional stock code.",
        "parameters": {"type": "object", "properties": {"sku": {"type": "string"}},
                       "required": ["sku"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "hours_lookup", "description": "Read only: look up a fictional station for a given day.",
        "parameters": {"type": "object", "properties": {"station": {"type": "string"}, "day": {"type": "string"}},
                       "required": ["station", "day"], "additionalProperties": False}}},
)
# Results are fixtures, never looked up on the host or network.
TOOL_CASES = (
    ("t01", "Tell me the stock count for SKU R12. Use stock_lookup and reply with just the integer from the tool.",
     "stock_lookup", {"sku": "R12"}, {"stock": 37}, "37"),
    ("t02", "Use the appropriate lookup tool to find Tuesday's opening time for Elm station. Reply with only the returned HH:MM.",
     "hours_lookup", {"station": "Elm", "day": "Tuesday"}, {"opens": "09:40"}, "09:40"),
    ("t03", "How many are in stock for this item: m-008? Get the true stock count via the tool, preserve lowercase and leading zeros, and reply with only the number.",
     "stock_lookup", {"sku": "m-008"}, {"stock": 0}, "0"),
    ("t04", "Please use the hours lookup for Birch on Friday. Say only the opening time in HH:MM from its result.",
     "hours_lookup", {"station": "Birch", "day": "Friday"}, {"opens": "13:05"}, "13:05"),
)
WARMUP = ("Reply with only READY.", "Reply with the result of 3+2 as one number only.")

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

def validate_base(base):
    p = urllib.parse.urlsplit(base.rstrip("/"))
    if (p.scheme != "http" or p.hostname not in {"localhost", "127.0.0.1", "::1"} or
            p.username or p.password or p.path != "/v1" or p.query or p.fragment):
        raise ValueError("base must be an HTTP loopback URL ending with /v1")
    if not p.port:
        raise ValueError("specify the model server port explicitly")
    return p.geturl()

def sse_payloads(response, expired=None):
    lines, total = [], 0
    while raw := response.readline(WIRE_LIMIT + 1):
        if expired is not None and expired():
            raise TimeoutError("absolute response deadline")
        total += len(raw)
        if total > WIRE_LIMIT:
            raise ValueError("oversized SSE response")
        raw = raw.rstrip(b"\r\n")
        if not raw:
            if lines:
                yield b"\n".join(lines)
                lines.clear()
        elif raw.startswith(b"data:"):
            lines.append(raw[5:].lstrip(b" "))
    if lines:
        yield b"\n".join(lines)

def pos_num(x):
    return isinstance(x, (float, int)) and not isinstance(x, bool) and math.isfinite(x) and x > 0

@dataclasses.dataclass
class Reply:
    content: str = ""
    tool_calls: list = dataclasses.field(default_factory=list)
    finish: str | None = None
    server_model: str | None = None
    ttfc_s: float | None = None
    first_tool_s: float | None = None
    e2e_s: float | None = None
    decode_tps: float | None = None
    decode_method: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    error: str | None = None

def decode(response, start, timeout, now=time.perf_counter):
    r = Reply()
    timings, usage, pieces = {}, {}, {}
    first, last, stream_done = None, None, False
    stream = "text/event-stream" in response.headers.get("Content-Type", "").lower()

    def event(d, at):
        nonlocal first, last
        if not isinstance(d, dict) or d.get("error"):
            raise ValueError("invalid completion or server returned an error")
        if isinstance(d.get("model"), str):
            r.server_model = d["model"]
        for target, key in ((timings, "timings"), (usage, "usage")):
            if isinstance(d.get(key), dict):
                target.update({k:v for k,v in d[key].items() if v is not None})
        for choice in d.get("choices") or []:
            if choice.get("index", 0) != 0:
                continue
            if choice.get("finish_reason"):
                r.finish = choice["finish_reason"]
            delta = choice.get("delta" if stream else "message") or {}
            content = delta.get("content") or ""
            if not isinstance(content, str):
                raise ValueError("non-text assistant content")
            r.content += content
            if stream and content.strip() and r.ttfc_s is None:
                r.ttfc_s = at - start
            got_tool = False
            for index, item in enumerate(delta.get("tool_calls") or []):
                idx = item.get("index", index)
                if type(idx) is not int or not 0 <= idx < 8:
                    raise ValueError("invalid tool-call index")
                acc = pieces.setdefault(idx, {"id": "", "type": None, "function": {"name": "", "arguments": ""}})
                for k in ("id", "type"):
                    if item.get(k) is not None:
                        if not isinstance(item[k], str) or (acc[k] and acc[k] != item[k]):
                            raise ValueError("invalid repeated tool-call metadata")
                        acc[k] = item[k]
                f = item.get("function") or {}
                for k in ("name", "arguments"):
                    if f.get(k) is not None:
                        if not isinstance(f[k], str):
                            raise ValueError("tool name and arguments must be strings")
                        acc["function"][k] += f[k]
                        got_tool = got_tool or bool(f[k])
            if stream and got_tool and r.first_tool_s is None:
                r.first_tool_s = at - start
            if stream and (content or got_tool or delta.get("reasoning_content") or delta.get("reasoning")):
                first = at if first is None else first
                last = at

    if stream:
        for raw in sse_payloads(response, lambda: now() - start > timeout):
            at = now()
            if at - start > timeout:
                raise TimeoutError("absolute response deadline")
            if raw == b"[DONE]":
                stream_done = True
                break
            event(json.loads(raw), at)
        if not stream_done:
            raise ValueError("SSE closed before DONE")
    else:
        raw = response.read(WIRE_LIMIT + 1)
        if len(raw) > WIRE_LIMIT:
            raise ValueError("oversized JSON response")
        event(json.loads(raw), now())
    if not r.finish:
        raise ValueError("missing completion finish reason")
    if pieces and set(pieces) != set(range(len(pieces))):
        raise ValueError("non-consecutive tool-call indices")
    r.tool_calls = [pieces[i] for i in sorted(pieces)]
    r.e2e_s = now() - start
    r.prompt_tokens = usage.get("prompt_tokens", timings.get("prompt_n"))
    r.completion_tokens = usage.get("completion_tokens", timings.get("predicted_n"))
    if pos_num(timings.get("predicted_per_second")):
        r.decode_tps, r.decode_method = timings["predicted_per_second"], "llama_server"
    elif pos_num(timings.get("predicted_n")) and pos_num(timings.get("predicted_ms")):
        r.decode_tps, r.decode_method = timings["predicted_n"] * 1000 / timings["predicted_ms"], "llama_server"
    elif (pos_num(r.completion_tokens) and r.completion_tokens > 1
            and last is not None and first is not None and last > first):
        # Counts reasoning/tool tokens too. Only possible with streamed
        # generation, reported usage and at least two timed generation deltas.
        r.decode_tps, r.decode_method = (r.completion_tokens - 1) / (last - first), "sse_estimate"
    return r

def invoke(base, model, messages, seed, timeout, tools=None, *, followup=False):
    body = dict(model=model, messages=messages, stream=True, stream_options={"include_usage": True},
                seed=seed, temperature=0, max_tokens=TOKEN_LIMIT, cache_prompt=False)
    if tools:
        body.update(tools=tools, tool_choice="none" if followup else "auto", parallel_tool_calls=False)
    req = urllib.request.Request(base + "/chat/completions", method="POST",
                                 data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    start = time.perf_counter()
    try:
        with OPENER.open(req, timeout=timeout) as response:
            return decode(response, start, timeout)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, urllib.error.URLError,
            urllib.error.HTTPError, TimeoutError, http.client.HTTPException) as exc:
        err = f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else f"{type(exc).__name__}: {str(exc)[:160]}"
        return Reply(e2e_s=time.perf_counter()-start, error=err)

def ask(prompt):
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]

def strict_text(r, answer):
    return not r.error and not r.tool_calls and r.finish in {"stop", "eos"} and r.content.strip() == answer

def strict_call(r, name, expected):
    if r.error or r.finish not in {"tool_calls", "tool"} or len(r.tool_calls) != 1 or r.content.strip():
        return None
    call = r.tool_calls[0]
    if call["type"] != "function" or not call["id"].strip() or call["function"]["name"] != name:
        return None
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate tool argument")
            result[key] = value
        return result
    try:
        args = json.loads(call["function"]["arguments"], object_pairs_hook=unique_pairs)
    except (TypeError, ValueError):
        return None
    return call if args == expected else None

def props_check(base, timeout):
    try:
        with OPENER.open(base.removesuffix("/v1") + "/props", timeout=timeout) as f:
            data = f.read(WIRE_LIMIT + 1)
        if len(data) > WIRE_LIMIT:
            raise ValueError("oversized props")
        p = json.loads(data)
        slots = p.get("total_slots")
        ctx = (p.get("default_generation_settings") or {}).get("n_ctx")
        return dict(verified=slots == 1 and ctx == 8192, reported_slots=slots, reported_context=ctx,
                    build=p.get("build_info"))
    except (ValueError, TypeError, AttributeError, OSError, urllib.error.URLError) as e:
        return dict(verified=False, error=type(e).__name__)

def aggregate(values):
    v = sorted(x for x in values if x is not None and math.isfinite(x))
    if not v:
        return {"n": 0, "median": None, "p95": None}
    return {"n": len(v), "median": statistics.median(v), "p95": v[math.ceil(0.95*len(v))-1]}

def summarize(rows):
    by_family = {}
    for family in sorted({r["family"] for r in rows}):
        subset = [r for r in rows if r["family"] == family]
        by_family[family] = {"n": len(subset), "passed": sum(x["passed"] for x in subset)}
    tools = [r for r in rows if r["family"] == "tool"]
    requests = [turn for row in rows for turn in row["turns"]]
    plain = [r["turns"][0] for r in rows if r["family"] != "tool"]
    phase_names = ("tool_call", "tool_reply")
    phases = {n: [r["turns"][i] for r in tools if len(r["turns"]) > i] for i,n in enumerate(phase_names)}
    phases["plain_answer"] = plain
    phases["long_format"] = [r["turns"][0] for r in rows if r["family"] == "long-format"]
    return {
        "by_family": by_family, "n_cases_completed": len(rows), "n_cases_passed": sum(r["passed"] for r in rows),
        "tool_call_passed": sum(r["call_passed"] for r in tools),
        "tool_followup_attempted": len(phases["tool_reply"]),
        "tool_followup_passed": sum(r["passed"] for r in tools),
        "n_requests": len(requests), "transport_errors": sum(bool(r["error"]) for r in requests),
        "generation_requests": sum(not r["error"] for r in requests),
        "latency_scope": "Completed requests, including wrong answers; timed errors are shown separately.",
        "percentile_method": "nearest rank",
        "phases": {phase: {"sample_requests": len(turns), "transport_errors": sum(bool(t["error"]) for t in turns),
            "ttfc_s": aggregate(t["ttfc_s"] for t in turns if not t["error"]),
            "first_tool_s": aggregate(t["first_tool_s"] for t in turns if not t["error"]),
            "e2e_s": aggregate(t["e2e_s"] for t in turns if not t["error"]),
            "errors_e2e_s": aggregate(t["e2e_s"] for t in turns if t["error"]),
            "decode_tps": {s: aggregate(t["decode_tps"] for t in turns if not t["error"] and t["decode_method"] == s)
                           for s in ("llama_server", "sse_estimate")}}
            for phase, turns in phases.items()},
        "tool_flow_e2e_s": aggregate(sum(t["e2e_s"] for t in r["turns"]) for r in tools
            if len(r["turns"]) == 2 and all(not t["error"] for t in r["turns"])),
    }

def atomic(path, payload):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(payload, f, indent=2, ensure_ascii=False, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

def run(base, model, profile, dest, timeout, runtime_note="", require_context=False):
    metadata = props_check(base, min(8, timeout))
    if require_context and not metadata["verified"]:
        raise SystemExit(f"server /props did not confirm 8192 context and one slot: {metadata}")
    source = json.dumps([CASES, TOOL_CASES, TOOLS, WARMUP, SYSTEM, SEED, TOKEN_LIMIT], sort_keys=True)
    report = dict(profile=profile, base=base, model=model, runtime_note=runtime_note, server=metadata,
                  config=dict(context_target=8192, parallel_target=1, request_timeout_s=timeout,
                              seed_start=SEED, temperature=0, max_tokens=TOKEN_LIMIT, cache_prompt=False,
                              warmup_requests=len(WARMUP), planned_cases=len(CASES)+len(TOOL_CASES)),
                  corpus_sha256=hashlib.sha256(source.encode()).hexdigest(),
                  harness_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  warmup=[], cases=[], complete=False)
    def save():
        report["summary"] = summarize(report["cases"])
        atomic(dest, report)
    save()
    for i, prompt in enumerate(WARMUP):
        report["warmup"].append(dataclasses.asdict(invoke(base, model, ask(prompt), SEED-100+i, timeout)))
        save()
    for i, (key, family, prompt, expected) in enumerate(CASES):
        answer = invoke(base, model, ask(prompt), SEED+i, timeout)
        row = dict(id=key, family=family, prompt=prompt, expected=expected, passed=strict_text(answer, expected),
                   turns=[dataclasses.asdict(answer)])
        report["cases"].append(row)
        save()
        print(f"{key} {'PASS' if row['passed'] else 'MISS'}", flush=True)
    for i, (key, prompt, name, args, fixture, expected) in enumerate(TOOL_CASES):
        seed = SEED+len(CASES)+2*i
        msgs = ask(prompt)
        r = invoke(base, model, msgs, seed, timeout, TOOLS)
        call = strict_call(r, name, args)
        row = dict(id=key, family="tool", prompt=prompt, expected=expected, expected_tool=name, expected_arguments=args,
                   call_passed=call is not None, passed=False, turns=[dataclasses.asdict(r)])
        if call:
            # No dispatched action, script, process, or API call. Use the fixed
            # fixture and API tool_call_id, with the same tool definitions.
            msgs.extend([{"role": "assistant", "content": None, "tool_calls": [call]},
                         {"role": "tool", "tool_call_id": call["id"], "content": json.dumps(fixture)}])
            followup = invoke(base, model, msgs, seed+1, timeout, TOOLS, followup=True)
            row["turns"].append(dataclasses.asdict(followup))
            row["passed"] = strict_text(followup, expected)
        report["cases"].append(row)
        save()
        print(f"{key} {'PASS' if row['passed'] else 'MISS'}", flush=True)
    report["complete"] = True
    save()
    print(json.dumps(report["summary"], sort_keys=True))
    return report

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", required=True, help="Loopback server URL ending in /v1")
    ap.add_argument("--model", required=True, help="Exact server model alias from /v1/models")
    ap.add_argument("--profile", required=True, choices=("minicpm", "lfm3-qad", "lfm3-dspark"))
    ap.add_argument("--report", type=Path, required=True)
    ap.add_argument("--timeout", type=float, default=35.0, help="Per request timeout in seconds")
    ap.add_argument("--runtime-note", default="", help="Record quant, GPU layers, cache and draft flags")
    ap.add_argument("--require-context", action="store_true", help="Fail if /props does not confirm 8192 and one slot")
    args = ap.parse_args()
    try:
        base = validate_base(args.base)
    except ValueError as exc:
        ap.error(str(exc))
    if not 1 <= args.timeout <= 120 or not args.report.parent.is_dir() or args.report.exists():
        ap.error("use a 1–120s deadline and a new report in an existing directory")
    run(base, args.model, args.profile, args.report, args.timeout, args.runtime_note, args.require_context)

if __name__ == "__main__":
    main()
