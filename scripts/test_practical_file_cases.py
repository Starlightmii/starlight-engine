"""Fixture tools + actual isolated runner; does not call a model endpoint."""
from unittest.mock import patch

import eval_agent_workflows as E
import practical_file_cases as P

CLOCK = """import datetime, sys
if len(sys.argv) == 2:
    stamp = datetime.datetime.fromtimestamp(int(sys.argv[1]), datetime.timezone.utc)
else:
    stamp = datetime.datetime.now(datetime.timezone.utc)
print(stamp.strftime("%H:%M:%S"))
"""
CSV = """import csv, sys
with open(sys.argv[1], newline='', encoding='utf-8') as f:
    print(sum(int(row['units']) for row in csv.DictReader(f)))
"""
VALIDATE = """def valid_port(value):
    return type(value) is int and 1 <= value <= 65535
if __name__ == '__main__':
    assert valid_port(443)
    assert not valid_port(65536)
    print('SELF-CHECK OK')
"""
PAGE = """<!doctype html><html><head><title>Starlight Checklist</title></head><body>
<header><h1>Launch Checklist</h1></header><main><p role="status">Ready to launch</p></main></body></html>"""
PROGRAMS = {
    "clock.py": (CLOCK, "python3 clock.py 3671"),
    "csv_total.py": (CSV, "python3 csv_total.py inventory.csv"),
    "validate.py": (VALIDATE, "python3 validate.py"),
    "index.html": (PAGE, None),
}


def fixture_chat(wrong_live_clock=False):
    from brain import universal as U
    def invoke(prompt, area, budget):
        U.reset_meta()
        case = next(c for c in P.CASES if c.prompt == prompt)
        if case.artifact == "worker.py":
            assert not U.execute("edit_file", {"path":"worker.py", "old":"PENDING", "new":"READY"},
                                 area / "history", "moonlight").get("error")
            command = "python3 worker.py"
        else:
            code, command = PROGRAMS[case.artifact]
            assert not U.execute("write_file", {"path":case.artifact, "content":code},
                                 area / "history", "moonlight").get("error")
        if wrong_live_clock and case.artifact == "clock.py":
            command = "printf '01:01:11\\n'"
        if command:
            result = U.execute("terminal", {"command":command}, area / "history", "moonlight")
            assert result.get("returncode") == 0 and not result.get("error"), result
        return "Completed controlled fixture."
    return invoke


def test_fixture_runs_all_with_bubblewrap_and_independent_receipts(monkeypatch):
    import local_inference
    # Keep provider creation inert; no outbound/inference network call.
    monkeypatch.setattr(local_inference, "context_size", lambda *a: 8192)
    monkeypatch.setattr(E, "voice_api_chat", fixture_chat())
    emitted = []
    rows = P.run_cases("http://127.0.0.1:9999/v1", "never-used", emitted.append)
    assert rows == emitted and len({r["id"] for r in rows}) == len(rows) == 5
    assert all(r["passed"] and r["independent_checks"] for r in rows), rows
    assert len([r for r in rows if r["live_terminal"]]) == 4
    html = next(r for r in rows if r["id"] == "practical-html-generate")
    assert html["live_expected_stdout"] is None and html["live_terminal"] == []
    assert not any(c.id in E.VALIDATORS for c in P.CASES)


def test_matching_echo_is_not_a_live_program_run(monkeypatch):
    import local_inference
    monkeypatch.setattr(local_inference, "context_size", lambda *a: 8192)
    monkeypatch.setattr(E, "voice_api_chat", fixture_chat(wrong_live_clock=True))
    monkeypatch.setattr(P, "CASES", (P.CASES[0],))
    rows = P.run_cases("http://127.0.0.1:9999/v1", "never-used", lambda _: None)
    row = rows[0]
    assert row["artifact_ok"] and row["expected_ok"] and not row["live_check_passed"] and not row["passed"]
