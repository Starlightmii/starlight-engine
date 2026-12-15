"""Observe a single saved terminal script under a bounded, read-only PTY.

This is an explicit process action. No tool arguments are reconstructed from
history. Only the selected source is copied. No desktop, network, or home bind.
"""
from __future__ import annotations

import errno
import math
import os
from pathlib import Path
import pty
import re
import selectors
import statistics
import subprocess
import tempfile
import termios
import time

from . import sandbox_runner

NUMERIC = ("initial_value", "rate_per_second", "frame_interval_ms")
CHECKS = ("continuous", "updates", "text_changes", "rgb_changes")
_MAX_BYTES = 256 * 1024
_SECONDS = 2.65
_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CONTROL_STRING = re.compile(r"\x1b(?:\]|\^|_|P).*?(?:\x07|\x1b\\|$)", re.S)
_COMMANDS = {".py": ["/usr/bin/python3", "-I", "-B", "-u"],
             ".sh": ["/usr/bin/bash", "--noprofile", "--norc"]}


def verification_hint(source):
    """Give the model a protocol reminder. Never infer the user's request or run code."""
    if (isinstance(source, str) and
            re.search(r"(?m)^[ \t]*while[ \t]+(?:True|1|true|:)[ \t]*[:;]", source[:12000])):
        return ('Unbounded loop in source. To test the saved program, call process with '
                'action="preview", path and checks=["continuous","updates"] plus text_changes '
                'for changing values and rgb_changes for changing colors. Do not run this loop in terminal.')
    return ("File saved. Use terminal for a finite test. For continuous output use process "
            "action=preview with path and the relevant checks. Only launch visibly on request.")


def _observe(work, name, cancelled):
    command = [*_COMMANDS[Path(name).suffix], "/project/" + name]
    argv = sandbox_runner.argv(work, command, timeout=5)
    boundary = len(argv) - len(command) - 1
    argv[boundary:boundary] = ["--setenv", "TERM", "xterm-256color",
                               "--setenv", "COLORTERM", "truecolor"]
    samples = []
    retained = 0
    start = time.monotonic()
    master, slave = pty.openpty()
    try:
        termios.tcsetwinsize(slave, (30, 100))
        with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=slave, stderr=subprocess.PIPE,
                              env={"PATH": "/usr/bin:/bin"}, start_new_session=True) as proc:
            os.close(slave)
            slave = None
            stderr = bytearray()
            interrupted = False
            try:
                with selectors.DefaultSelector() as sel:
                    sel.register(master, selectors.EVENT_READ)
                    sel.register(proc.stderr, selectors.EVENT_READ)
                    while sel.get_map() and time.monotonic()-start < _SECONDS:
                        if cancelled():
                            interrupted = True
                            break
                        for key, _ in sel.select(.05):
                            try:
                                data = os.read(key.fd, 8192)
                            except OSError as exc:
                                if key.fd != master or exc.errno != errno.EIO:
                                    raise
                                data = b""
                            if not data:
                                sel.unregister(key.fileobj)
                                continue
                            retained += len(data)
                            if retained > _MAX_BYTES or len(samples) >= 4096:
                                raise ValueError("Preview exceeded the bounded output window. Reduce output frequency.")
                            if key.fd == master:
                                samples.append((time.monotonic()-start, data))
                            else:
                                stderr.extend(data)
                elapsed = time.monotonic()-start
                code = proc.poll()
            finally:
                if proc.poll() is None:
                    sandbox_runner.kill(proc)
                proc.wait(timeout=3)
        if interrupted or cancelled():
            return {"cancelled": True, "status": "cancelled", "verified": False}
        if code not in (None, 0):
            diagnostic = stderr[-480:].decode("utf-8", "replace")
            return {"error": "Preview exited early. " + diagnostic,
                    "status": "error", "returncode": code, "verified": False}
        return _facts(samples, elapsed, code is None)
    finally:
        if slave is not None:
            os.close(slave)
        os.close(master)


def _paint(state, escape):
    """Track a small subset of SGR. Reject illegal components, never clamp."""
    params = escape[2:-1]
    if not escape.endswith("m") or not re.fullmatch(r"[\d;]{0,96}", params):
        return
    codes = [int(v or 0) if len(v)<=3 else -1 for v in params.split(";")]
    i = 0
    while i<len(codes):
        code=codes[i]
        i+=1
        if code==0:
            state.clear()
        elif code in (38,48):
            state.pop(code,None)
            if codes[i:i+1]==[2]:
                rgb=tuple(codes[i+1:i+4])
                if len(rgb)==3 and all(0<=v<=255 for v in rgb):
                    state[code]=rgb
                i+=4
            elif codes[i:i+1]==[5]:
                i+=2
        elif 30<=code<=39 or 90<=code<=97:
            state.pop(38,None)
        elif 40<=code<=49 or 100<=code<=107:
            state.pop(48,None)


def _frames(samples):
    # Coalesce a frame split across several PTY reads. Never infer animation
    # from the ordering of escape sequences inside a single paint burst.
    buf = bytearray()
    first = 0
    for stamp, chunk in samples:
        if buf and stamp-first>=.025:
            yield first,buf.decode("utf-8","replace")
            buf.clear()
        if not buf:
            first=stamp
        buf.extend(chunk)
    if buf:
        yield first,buf.decode("utf-8","replace")


_SCALAR = re.compile(r"(?<![\d.])[-+]?\d{1,12}(?::[0-5]\d){0,2}(?:\.\d{1,8})?(?![\d.:])")


def _value(text):
    """Extract one unambiguous scalar or a colon-separated duration in seconds."""
    values=_SCALAR.findall(text)
    if len(values)!=1:
        return None
    parts=values[0].lstrip("+-").split(":")
    number=0.
    for part in parts:
        number=number*60+float(part)
    return -number if values[0].startswith("-") else number


def _numeric(samples, expected):
    """Use every observation, but only send three excerpts to the model."""
    verdict=dict.fromkeys(expected,False)
    if "frame_interval_ms" in expected and len(samples)>=3:
        period=expected["frame_interval_ms"]
        gaps=[b["ms"]-a["ms"] for a,b in zip(samples,samples[1:])]
        # PTY output can be coalesced under load. Require agreement across
        # the series, tolerating isolated long scheduling gaps.
        tolerance=max(12,period*.18)
        verdict["frame_interval_ms"]=(
            abs(statistics.median(gaps)-period)<=tolerance
            and sum(abs(g-period)<=tolerance for g in gaps)>=len(gaps)*.7)
    if not ("initial_value" in expected or "rate_per_second" in expected):
        return verdict
    points=[(row["ms"]/1000,_value(row["text"])) for row in samples]
    if not points or any(v is None for t,v in points):
        return verdict
    t0,y0=points[0]
    if "initial_value" in expected:
        verdict["initial_value"]=math.isclose(y0,expected["initial_value"],abs_tol=.05,rel_tol=0)
    if "rate_per_second" in expected:
        rate=expected["rate_per_second"]
        span=points[-1][0]-t0
        quantized=all(float(y).is_integer() for _,y in points)
        # Integer truncation can lag by just under one unit. It does not
        # explain a full extra increment at the beginning of a frame.
        drift=.025+abs(rate)*.055
        early=(.5 if quantized else .05)+drift
        late=(1. if quantized else .05)+drift
        sign=-1 if rate<0 else 1
        verdict["rate_per_second"]=(span>=1.5 and len(points)>=3 and
            all(-late<=(y-y0)*sign-abs(rate)*(t-t0)<=early for t,y in points) and
            all((b-a)*rate>=0 for (_,a),(_,b) in zip(points,points[1:])) and
            (points[-1][1]!=y0 if rate else all(y==y0 for _,y in points)))
    return verdict


def _facts(samples, elapsed, alive):
    observations = []
    state = {}
    tail = ""
    for stamp, chunk in _frames(samples):
        text = _CONTROL_STRING.sub("",tail+chunk)
        tail = ""
        esc = text.rfind("\x1b")
        if esc >= 0 and re.fullmatch(r"\x1b(?:\[[0-?]*[ -/]*)?", text[esc:]):
            tail, text = text[esc:][:96], text[:esc]
        colors = set()
        pieces=[]
        offset=0
        for match in _ESCAPE.finditer(text):
            fragment=text[offset:match.start()]
            if fragment.strip():
                colors.update(state.values())
            pieces.append(fragment)
            _paint(state,match[0])
            offset=match.end()
        if text[offset:].strip():
            colors.update(state.values())
        pieces.append(text[offset:])
        visible = " ".join("".join(c for c in "".join(pieces)
                                    if c.isprintable() or c.isspace()).split())[:240]
        if visible:
            observations.append((stamp,visible,colors))
    text_samples = [(t, v) for t,v,_ in observations if v]
    paint = [(t, c) for t,_,c in observations if c]
    def differs(items):
        return bool(items and any(t-items[0][0] >= .25 and value != items[0][1]
                                  for t,value in items[1:]))
    indices = sorted({0, len(text_samples)//2, len(text_samples)-1}) if text_samples else []
    measured=[{"ms":round(t*1000), "text":text} for t,text in text_samples]
    return {"observed_ms": round(elapsed*1000), "output_samples": len(observations),
            "_measurements":measured,
            "distinct_rgb": len(set().union(*(c for _,c in paint))),
            "samples": [measured[i] for i in indices],
            "checks": {"continuous": alive and elapsed >= _SECONDS,
                       "updates": bool(text_samples and text_samples[-1][0]-text_samples[0][0]>=.25),
                       "text_changes": differs(text_samples), "rgb_changes": differs(paint)}}


def preview(path, checks, *, cancelled, expected=None):
    from desktop import host_files
    expected = expected or {}
    if not isinstance(expected,dict) or any(k not in NUMERIC or type(v) is not int or abs(v)>10**9
                                            for k,v in expected.items()):
        raise ValueError("Invalid numeric preview expectations.")
    if "frame_interval_ms" in expected and not 40<=expected["frame_interval_ms"]<=1000:
        raise ValueError("A short preview can measure frame intervals from 40 to 1000 milliseconds.")
    checks = list(dict.fromkeys(checks))
    if not checks or any(c not in CHECKS for c in checks):
        raise ValueError("Choose checks from " + ", ".join(CHECKS))
    source = host_files.read(path)
    name = Path(source["path"]).name
    if source["truncated"] or Path(name).suffix not in _COMMANDS:
        raise ValueError("Preview needs a complete single .py or .sh file up to 12000 characters.")
    if cancelled():
        return {"cancelled":True, "status":"cancelled", "verified":False}
    base = {"kind":"preview", "path":source["path"], "sha256":source["sha256"],
            "environment":"isolated_pty", "running":False}
    try:
        with tempfile.TemporaryDirectory(prefix="starlight-preview-") as directory:
            (Path(directory)/name).write_bytes(source["content"].encode("utf-8"))
            observed = _observe(directory, name, cancelled)
        if observed.get("cancelled") or "error" in observed:
            return {**base, **observed, "required":checks, "expected":expected}
        if host_files.read(path)["sha256"] != source["sha256"]:
            raise ValueError("Source changed during preview. Inspect the current version.")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {**base, "verified":False, "status":"error", "error":str(exc)[:240],
                "verification_state":"inconclusive"}
    measurements=observed.pop("_measurements",observed["samples"])
    if expected:
        observed["checks"].update(_numeric(measurements,expected))
        observed["expected"]=expected
    failed = [name for name in [*checks,*expected] if not observed["checks"][name]]
    result = {**base, **observed, "required":checks, "status":"error" if failed else "completed",
              "verified":not failed, "verification_state":"failed" if failed else "passed"}
    if failed:
        result["error"] = "Normal program path failed: " + ", ".join(failed) + ". Repair the source, then repeat these checks."
        if "frame_interval_ms" in failed:
            result["interval_diagnostic"]="Match the requested delay in milliseconds between displayed frames."
        if any(key in failed for key in ("initial_value","rate_per_second")):
            result["numeric_diagnostic"]=(
                "Print a single numeric value or HH:MM:SS per frame. Render the initial value BEFORE advancing. "
                "Derive progress from time.monotonic() minus the start time, never from frame count.")
        if "rgb_changes" in failed:
            result["color_diagnostic"]=(
                "No changing 24-bit colors on text. ANSI 31 or 32 are palette indexes. "
                "Vary integer r,g,b in 0..255 over time. In Python use "
                r'f"\x1b[38;2;{r};{g};{b}m{text}\x1b[0m"'
                " and flush each frame.")
        if "updates" in failed:
            result["output_diagnostic"]="No repeated visible stdout. Check the entry point, blocking input and flushing."
    return result


class PreviewBook:
    """An earlier failed check cannot be removed by weakening the next call."""
    def __init__(self):
        self.entries = {}

    def observe(self, path, checks, cancelled, expected=None):
        from desktop import host_files
        try:
            key = str(host_files.path(path, missing=True))
            required, constraints, _ = self.entries.get(key, ([], {}, None))
            expected=expected or {}
            if any(k in constraints and constraints[k]!=v for k,v in expected.items()):
                raise ValueError("An existing preview assertion cannot be replaced with a different value.")
            constraints={**constraints,**expected}
            required = list(dict.fromkeys([*required, *checks]))
            self.entries[key] = required, constraints, None
            result = preview(key, required, cancelled=cancelled, expected=constraints)
            if result.get("verified") is True:
                self.entries[key] = required, constraints, result["sha256"]
            return result
        except (OSError, ValueError) as exc:
            return {"error":str(exc)[:240], "stage":"preview", "execution_started":False,
                    "verified":False, "verification_state":"inconclusive"}

    def accept_tested(self, written, observation):
        """Only a verified commit of the exact previewed bytes can resolve a failure."""
        key=written.get("path")
        if not written.get("verified") or not observation.get("verified") or key not in self.entries:
            return False
        required,constraints,_=self.entries[key]
        if (not written.get("sha256") or written["sha256"]!=observation.get("sha256")
                or constraints!=observation.get("expected",{})
                or any(observation.get("checks",{}).get(c) is not True for c in [*required,*constraints])):
            return False
        self.entries[key]=required,constraints,written["sha256"]
        return True

    def unresolved(self):
        from desktop import host_files
        for path, (_, _, digest) in self.entries.items():
            if digest:
                try:
                    if host_files.read(path)["sha256"] == digest:
                        continue
                except (OSError, ValueError):
                    pass
            return "Normal-path checks are missing or stale for " + Path(path).name[:100] + "."
        return None
