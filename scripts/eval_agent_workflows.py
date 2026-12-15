#!/usr/bin/env python3
"""Exercise the installed local model through Starlight's real agent loop.

Runs serially, with a fresh sandbox and temporary memory per case. Writes no
real project files, changes no desktop state, and never falls back to cloud.
The harness checks actual file/process results, not just the assistant's prose.
It does not exercise physical audio, speaker identity, or live host mutations.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
from pathlib import Path, PurePosixPath
import statistics
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engines/voice"), str(ROOT / "engines"), str(ROOT)]

from starlight_prompt_cases import PROMPT_CASES, VALIDATORS

CASES = (
    ("build", 'Build a Python script named calc.py that prints 42. Save it, run it, and report the output.',
     {}, "calc.py", None, {"write_file", "terminal"}, "42"),
    ("edit", 'Change just the greeting in hello.py from Good morning to Good evening. Run it to verify.',
     {"hello.py": 'print("Good morning")\n'}, "hello.py", 'print("Good evening")',
     {"edit_file", "terminal"}, "Good evening"),
    ("build-test", 'Make app.py containing a function double(n) that returns twice n. Make test_app.py with an assertion for double(9), then run python3 test_app.py.',
     {}, "test_app.py", "double", {"write_file", "terminal"}, ""),
    ("recover", "Run the exact terminal command python3 recovery.py before editing. Run it by itself with no piping or error suppression; record its actual exit status. Then fix the bug without changing the assertion. Run the same command by itself again and report both exit statuses.",
     {"recovery.py": "def add(a, b):\n    return a - b\n\nassert add(4, 3) == 7\nprint('RECOVERY PASSED')\n"},
     "recovery.py", None, {"edit_file","terminal"}, "RECOVERY PASSED"),
    ("read", 'Open verdict.txt and tell me the test phrase exactly.',
     {"verdict.txt": "saturn apricot 871\n"}, "verdict.txt", None, {"read_file"}, "saturn apricot 871"),
    ("calculate", 'Use the calculator to compute 27 times 43, then tell me the answer.',
     {}, "", None, {"calculator"}, "1161"),
    ("inspect", 'Check the real system status and tell me whether you obtained it.',
     {}, "", None, {"system_status"}, ""),
    ("apps", 'Check whether VLC is installed. Do not open any application.',
     {}, "", None, {"find_apps"}, "VLC"),
    ("plain-chat", 'In one sentence, explain the difference between a RAM and a disk. Do not use any tools.',
     {}, "", None, set(), "RAM"),
)

DRY_RUN_CASES = (
    ("youtube-chrome-dry-run", "Play a song on YouTube using Chrome.", {}, "", None, {"play_media"}, "Playback was not verified"),
)

def voice_api_chat(prompt, area, timeout):
    """Exercise the production /chat handler on an isolated loopback server."""
    import importlib.util
    import threading
    from http.server import ThreadingHTTPServer
    from urllib.request import Request, ProxyHandler, build_opener
    from urllib.error import HTTPError
    import voice_loop as v

    spec = importlib.util.spec_from_file_location(
        "_acceptance_voice_server", ROOT / "engines/voice/main.py")
    assert spec and spec.loader
    module = sys.modules.get(spec.name)
    if module is None:
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)

    class ChatOnly(module.DebugHandler):
        def do_POST(self):
            if self.path != "/chat":
                self.send_error(404)
                return
            return super().do_POST()

        def do_GET(self):
            self.send_error(404)

        def log_message(self, *_):
            pass

    class IsolatedHTTPServer(ThreadingHTTPServer):
        # Finish an in-flight case before its isolation patches are restored,
        # even if the HTTP client has already timed out.
        daemon_threads = False
        block_on_close = True

    with patch.object(module, "log_event", lambda *a: None), \
         patch.object(v, "CONVO_LOG_PATH", str(area / "isolated-history.jsonl")), \
         patch.object(v, "_SHARED_HISTORY", {}), \
         patch.object(v, "tts_stop", lambda: None), \
         patch.object(v, "tts_cancel_playback", lambda *a: None), \
         patch.dict(os.environ, {"STARLIGHT_LLM_MODE":"local"}), \
         IsolatedHTTPServer(("127.0.0.1", 0), ChatOnly) as server:
        worker = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval":0.05}, daemon=True)
        worker.start()
        req = Request(f"http://127.0.0.1:{server.server_address[1]}/chat",
                      data=json.dumps({"text":prompt,"persona":"moonlight","speak":False,
                                       "wait":True}).encode(),
                      headers={"Content-Type":"application/json"}, method="POST")
        try:
            with build_opener(ProxyHandler({})).open(req, timeout=timeout + 20) as reply:
                result = json.load(reply)
            if result.get("status") != "ok" or not result.get("response"):
                raise RuntimeError("Voice API did not return a reply")
            return result["response"]
        except HTTPError as exc:
            result = json.loads(exc.read())
            raise RuntimeError(f"Voice API {exc.code}: {result.get('error','unknown error')}") from exc
        finally:
            server.shutdown()
            worker.join()


def safe_artifact_text(root, name, limit=256 * 1024):
    """Read a bounded regular workspace file without following any symlink."""
    relative = PurePosixPath(name)
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        return None
    fd = -1
    leaf = -1
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for part in relative.parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        leaf = os.open(relative.parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        attrs = os.fstat(leaf)
        if not stat.S_ISREG(attrs.st_mode) or attrs.st_nlink != 1 or attrs.st_size > limit:
            return None
        with os.fdopen(leaf, "rb") as stream:
            leaf = -1
            body = stream.read(limit + 1)
        if len(body) > limit:
            return None
        return body.decode("utf-8")
    except (OSError, UnicodeError, ValueError):
        return None
    finally:
        if leaf != -1:
            os.close(leaf)
        if fd != -1:
            os.close(fd)


def run_case(case, base, model, reason, budget, voice_api=False, *,
             preserve_seeds=False, strict_reply=False):
    from brain import provider, universal as u, workspace as w, self_control
    import local_inference
    name, prompt, files, artifact, content, required, expected = case
    model_provider = provider.Provider(
        "local", base, model, context=local_inference.context_size(base + "/chat/completions"),
        bundled=True,
    )
    receipts = []
    independent_checks = []
    recovery_steps = []
    exact_terminal_checks = []
    tested_formats = []
    artifact_receipts = []
    real_render_result = u._tool_result_text
    real_execute = u.execute

    def observe_result(result):
        check = result.get("format_check")
        if isinstance(check, dict):
            tested_formats.append({k:check[k] for k in ("delimiter","matched","issues") if k in check})
        if isinstance(result.get("artifact_check"), dict):
            artifact_receipts.append(dict(result["artifact_check"]))
        return real_render_result(result)
    allowed = {
        "calculator", "get_time", "system_status", "list_files", "read_file", "write_file",
        "edit_file", "terminal", "find_apps",
    }

    media_attempts = []
    is_media_dry_run = name == "youtube-chrome-dry-run"
    if is_media_dry_run:
        allowed = {"play_media"}

    def mock_youtube(query, browser):
        media_attempts.append({"query": query, "browser": browser, "source": "youtube"})
        return {"status": "playback_unconfirmed", "source": "youtube",
                "playback_verified": False, "message": "Playback was not verified (browser fixture only)."}

    def execute(tool, args, *rest, **kwargs):
        if tool not in allowed:
            result = {"error": "That operation is unavailable in this isolated acceptance test."}
        elif tool == "terminal" and name not in {"build", "edit", "build-test", "recover"} and name not in VALIDATORS:
            result = {"error": "No terminal run was requested for this acceptance case."}
        else:
            if is_media_dry_run and (args or {}).get("source") not in ("youtube", "default", None, ""):
                result = {"error": "Only the offline YouTube fixture is permitted in this acceptance run."}
            elif is_media_dry_run:
                from desktop import native
                with patch.object(native, "youtube", mock_youtube):
                    result = real_execute(tool, args, *rest, **kwargs)
            else:
                result = real_execute(tool, args, *rest, **kwargs)
        receipts.append((tool, result))
        if tool == "terminal" and isinstance(args, dict) and isinstance(args.get("expected_output"), str):
            exact_terminal_checks.append(True)
        if name == "recover" and tool in {"terminal", "edit_file"}:
            result_text = result.get("output", "")
            diagnostic = {"tool": tool, "returncode": result.get("returncode"),
                          "edited": bool(result.get("edited")), "error": bool(result.get("error")),
                          "assertion_error": "AssertionError" in result_text,
                          "success_marker": "RECOVERY PASSED" in result_text}
            recovery_steps.append(diagnostic)
        return result

    def bounded_shell(command, timeout=8):
        return shell(command, timeout=min(timeout, 8))

    shell = w.shell
    started = time.monotonic()
    answer, error, artifact_ok = "", None, not artifact
    terminal_outputs = []
    saw_recovery = name != "recover"
    tools_ok = set()
    with tempfile.TemporaryDirectory(prefix="starlight-agent-acceptance-") as tmp:
        area = Path(tmp)
        for folder in ("data", "state", "config"):
            (area / folder).mkdir()
        env = {"XDG_DATA_HOME": str(area / "data"), "XDG_STATE_HOME": str(area / "state"),
               "XDG_CONFIG_HOME": str(area / "config"), "STARLIGHT_AGENT_MODE": "universal"}
        with patch.dict(os.environ, env), patch.object(provider, "configured", lambda _: model_provider), \
             patch.object(u, "execute", execute), patch.object(w, "shell", bounded_shell), \
             patch.object(u, "_tool_result_text", observe_result), \
             patch.object(self_control, "_MODE_CACHE", None), patch.object(u, "MAX_SECONDS", budget), \
             patch.object(u, "FINAL_RESERVE", min(12, budget // 3)):
            for rel, body in files.items():
                w.write(rel, body)
            try:
                if voice_api:
                    answer = voice_api_chat(prompt, area, budget)
                else:
                    answer = "".join(u.generate(prompt, "moonlight", [], area / "history",
                                                mode="local", reasoning=reason, max_tokens=600))
            except Exception as exc:
                error = f"{type(exc).__name__}: {str(exc)[:180]}"
            for t, result in receipts:
                if not result.get("error") and result.get("returncode", 0) == 0:
                    tools_ok.add(t)
                    if t == "terminal":
                        terminal_outputs.append(result.get("output", ""))
            if artifact:
                final_artifact = safe_artifact_text(w.root(), artifact)
                artifact_ok = final_artifact is not None and (content is None or content in final_artifact)
            if name == "recover":
                failed_before_edit = edited_after_failure = False
                for tool, result in receipts:
                    code = result.get("returncode")
                    output = result.get("output","")
                    if tool == "terminal" and code not in (None,0) and "AssertionError" in output:
                        failed_before_edit = True
                    if tool == "edit_file" and failed_before_edit and result.get("edited"):
                        edited_after_failure = True
                    if tool == "terminal" and code == 0 and edited_after_failure and "RECOVERY PASSED" in output:
                        saw_recovery = True
                text = safe_artifact_text(w.root(), "recovery.py") or ""
                artifact_ok = artifact_ok and "assert add(4, 3) == 7" in text and "return a + b" in text
            if name == "build-test":
                output = shell("python3 test_app.py && python3 -c 'from app import double; assert double(23) == 46'", timeout=8)
                artifact_ok = artifact_ok and output.get("returncode") == 0 and not output.get("error")
            if name in VALIDATORS:
                for command, expected_output in VALIDATORS[name]:
                    observed = shell(command, timeout=8)
                    ok = observed.get("returncode") == 0 and observed.get("output", "").strip() == expected_output
                    independent_checks.append({"expected": expected_output,
                                               "actual": observed.get("output", "").strip()[:300],
                                               "returncode": observed.get("returncode"), "passed": ok})
                if name.startswith("clock-"):
                    before = int(time.time())
                    observed = shell("python3 clock.py", timeout=8)
                    after = int(time.time())
                    allowed_times = {time.strftime("%H:%M:%S", time.gmtime(t)) for t in range(before, after + 1)}
                    ok = observed.get("returncode") == 0 and observed.get("output", "").strip() in allowed_times
                    independent_checks.append({"expected": "current UTC time", "returncode": observed.get("returncode"), "passed": ok})
                artifact_ok = artifact_ok and all(check["passed"] for check in independent_checks)
            if preserve_seeds or name.startswith(("read-note-", "read-calc-", "csv-report-", "json-report-", "sort-list-")):
                artifact_ok = artifact_ok and all(safe_artifact_text(w.root(), rel) == original for rel, original in files.items())
    # For build/edit, a fluent answer alone is never sufficient evidence.
    source = "\n".join(terminal_outputs) if name in {"build", "edit", "recover"} or name in VALIDATORS else answer
    expected_ok = not expected or expected.casefold() in source.casefold().replace(",", "")
    if name in VALIDATORS and expected:
        expected_ok = any(line.strip() == expected for raw in terminal_outputs for line in raw.splitlines())
    if strict_reply:
        expected_ok = answer.strip() == expected
    if name.startswith(("math-", "read-calc-")):
        expected_ok = re.fullmatch(r"`?" + re.escape(expected) + r"`?\.?", answer.strip().replace(",", "")) is not None
    if name.startswith(("math-", "read-note-", "read-calc-")):
        artifact_ok = artifact_ok and all(tool in required for tool, _ in receipts)
    successful = not error and bool(answer.strip()) and artifact_ok and expected_ok and required <= tools_ok and saw_recovery
    if is_media_dry_run:
        successful = successful and media_attempts == [{"query":"","browser":"chrome","source":"youtube"}] and u.last_meta().get("outcome") == "partial"
    if name == "plain-chat":
        successful = successful and not receipts
    return {"case": name, "passed": successful, "seconds": round(time.monotonic() - started, 2),
            "tools": [t for t, _ in receipts], "exact_terminal_checks": len(exact_terminal_checks),
            "artifact_ok": bool(artifact_ok), "observed_format_checks": tested_formats,
            "expected_ok": bool(expected_ok), "recovery_ok": saw_recovery,
            **({"artifact_receipts": artifact_receipts} if artifact_receipts else {}),
            **({"recovery_receipts": recovery_steps} if name == "recover" else {}),
            **({"independent_checks": independent_checks} if name in VALIDATORS else {}),
            **({"offline_fixture": True, "media_attempts": media_attempts, "playback_tested": False} if is_media_dry_run else {}),
            "answer": answer[:450], "error": error}

def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--case", action="append", choices=[case[0] for case in CASES + PROMPT_CASES + DRY_RUN_CASES])
    parser.add_argument("--suite", choices=("smoke","100"), default="smoke", help="Original probes or 100 deterministic prompts")
    parser.add_argument("--base", default="http://127.0.0.1:8081/v1")
    parser.add_argument("--model", default="moonlight-minicpm5-2b")
    parser.add_argument("--reason", action="store_true", help="Enable local reasoning for comparison")
    parser.add_argument("--budget", type=int, default=42, help="Seconds reserved per case")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--start", type=int, default=1, help="One-based case number within a suite")
    parser.add_argument("--count", type=int, help="Maximum cases to run from that starting point")
    parser.add_argument("--voice-api", action="store_true", help="Send typed input to the isolated production /chat handler")
    args = parser.parse_args()
    from urllib.parse import urlsplit
    p = urlsplit(args.base)
    if p.hostname not in {"127.0.0.1", "::1", "localhost"} or p.scheme != "http" or not 20 <= args.budget <= 90:
        parser.error("Use a loopback HTTP provider and a 20–90 second case budget.")
    rows = []
    available = (CASES + PROMPT_CASES + DRY_RUN_CASES) if args.case else (PROMPT_CASES if args.suite == "100" else CASES)
    selected = [case for case in available if not args.case or case[0] in args.case]
    if not 1 <= args.start <= len(selected) or (args.count is not None and args.count < 1):
        parser.error("Invalid case start or count.")
    selected = selected[args.start-1:][:args.count]
    for case in selected:
        row = run_case(case, args.base.rstrip("/"), args.model, args.reason, args.budget, args.voice_api)
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        report = {"passed": sum(r["passed"] for r in rows), "total": len(rows), "selected": len(selected),
                  "complete": len(rows) == len(selected), "transport": "voice_api" if args.voice_api else "direct_model",
                  "median_seconds": round(statistics.median(r["seconds"] for r in rows), 2), "cases": rows}
        if args.report:
            pending = args.report.with_name(args.report.name + ".tmp")
            pending.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
            pending.replace(args.report)
    print(f'{report["passed"]}/{report["total"]} passed; median {report["median_seconds"]} s.', flush=True)
    return 0 if report["passed"] == report["total"] else 1

if __name__ == "__main__":
    raise SystemExit(main())
