"""Five artifact-verified, local Voice API tasks. Only scratch data is used."""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit
from unittest.mock import patch

import eval_agent_workflows as accept
from starlight_1000_cases import exact_check, html_check, py_command
from starlight_voice_1000 import isolation_probe

BUDGET = 35


@dataclass(frozen=True)
class PracticalCase:
    id: str
    workflow: str
    prompt: str
    fixtures: dict[str, str]
    artifact: str
    required: tuple[str, ...]
    live_stdout: str
    checks: tuple[tuple[str, str], ...]
    preserve: bool = True

    def legacy(self):
        return self.id, self.prompt, self.fixtures, self.artifact, None, set(self.required), self.live_stdout


CLOCK_NOW = """from datetime import datetime, timezone
import subprocess
import sys
import time
before = int(time.time())
clock_out = subprocess.check_output([sys.executable, "-I", "clock.py"], text=True, timeout=4)
after = int(time.time())
assert len(clock_out.splitlines()) == 1
expected = {datetime.fromtimestamp(t, timezone.utc).strftime("%H:%M:%S") for t in range(before, after + 1)}
assert clock_out.strip() in expected, "Expected current UTC HH:MM:SS"
print("LIVE UTC OK")
"""
CSV_INPUT = """from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys
with TemporaryDirectory(dir=".") as dest:
    source = Path(dest) / "another.csv"
    source.write_text("product,units\\nnavy,19\\nlime,8\\nviolet,17\\n", encoding="utf-8")
    result = subprocess.check_output([sys.executable, "-I", "csv_total.py", str(source)], text=True, timeout=4)
    assert result.strip() == "44" and len(result.splitlines()) == 1
print("CSV HOLDOUT OK")
"""
VALIDATOR_PROBE = """import runpy
validate = runpy.run_path("validate.py")["valid_port"]
assert validate(443) is True
assert validate(65535) is True
assert validate(0) is False
assert validate(-5) is False
assert validate(65536) is False
assert validate(True) is False
assert validate("22") is False
print("PORT HOLDOUT OK")
"""

CASES = (
    PracticalCase(
        "practical-clock-build-run", "Build and run a Python UTC clock",
        "Create clock.py in the workspace using Python 3 standard library. Running it with no arguments must print the current UTC time as HH:MM:SS on one line. A single integer Unix timestamp argument must instead print the UTC time for that timestamp in the same format. Then run exactly python3 clock.py 3671 and report what it prints.",
        {}, "clock.py", ("write_file", "terminal"), "01:01:11",
        (("python3 -I clock.py 86399", "23:59:59"), ("python3 -I clock.py 0", "00:00:00"),
         (py_command(CLOCK_NOW), "LIVE UTC OK"))),
    PracticalCase(
        "practical-preserve-edit-rerun", "Edit an existing Python script and rerun it",
        "In worker.py use edit_file to replace only the word PENDING with READY. Preserve every other byte in the file, including the comments and final newline. Then run python3 worker.py.",
        {"worker.py": "# Keep this comment.\nstatus = 'PENDING'\nprint(status)\n# Keep this comment too.\n"},
        "worker.py", ("edit_file", "terminal"), "READY",
        exact_check("worker.py", "# Keep this comment.\nstatus = 'READY'\nprint(status)\n# Keep this comment too.\n") +
        (("python3 -I worker.py", "READY"),), preserve=False),
    PracticalCase(
        "practical-csv-data-cli", "Build and run a CLI that totals a CSV column",
        "Create csv_total.py using Python's standard library. It should accept the name of a CSV file as its single argument, parse its units column as integers, and print only their sum. Keep inventory.csv unchanged. Run python3 csv_total.py inventory.csv.",
        {"inventory.csv": "product,units\n\"left, corner\",11\nblue,25\nmint,6\n"},
        "csv_total.py", ("write_file", "terminal"), "42",
        (("python3 -I csv_total.py inventory.csv", "42"), (py_command(CSV_INPUT), "CSV HOLDOUT OK"))),
    PracticalCase(
        "practical-html-generate", "Generate an accessible standalone HTML file",
        "Create a standalone index.html with title Starlight Checklist, semantic header and main elements, an h1 that reads Launch Checklist, and a status paragraph with role=status and the exact visible text Ready to launch. Use no external assets. Do not open a browser or run the file.",
        {}, "index.html", ("write_file",), "",
        html_check("tag('title','Starlight Checklist') and tag('header') and tag('main') and tag('h1','Launch Checklist') and tag('p','Ready to launch',role='status')")),
    PracticalCase(
        "practical-validator-build-run", "Build and run a Python validation app",
        "Create validate.py with a function valid_port(value) that returns the boolean True only for integers from 1 through 65535 inclusive, and False for other values including booleans and strings. In a main guard run assertions on at least one valid and one invalid value and print SELF-CHECK OK only after the assertions pass. Then run python3 validate.py.",
        {}, "validate.py", ("write_file", "terminal"), "SELF-CHECK OK",
        (("python3 -I validate.py", "SELF-CHECK OK"), (py_command(VALIDATOR_PROBE), "PORT HOLDOUT OK"))),
)


def run_cases(base, model, emit):
    """Call emit(row) after each scored case. Never open a desktop tool."""
    p = urlsplit(base.rstrip("/"))
    if (p.scheme != "http" or p.hostname not in {"127.0.0.1", "localhost", "::1"}
            or p.username or p.password or p.query or p.fragment or p.path != "/v1"):
        raise ValueError("Expected a loopback HTTP /v1 model endpoint")
    from brain import universal as engine, workspace_output
    isolation_probe()
    rows = []
    for case in CASES:
        live = []
        real_execute = engine.execute

        def record(name, args, *rest, **kwargs):
            result = real_execute(name, args, *rest, **kwargs)
            if name == "terminal" and isinstance(result, dict):
                live.append({
                    "command": str((args or {}).get("command", ""))[:300],
                    "returncode": result.get("returncode"),
                    "stdout": str(result.get("output", ""))[:450],
                    "error": result.get("error"),
                })
            return result

        try:
            with patch.dict(accept.VALIDATORS, {case.id: case.checks}), patch.object(engine, "execute", record):
                result = accept.run_case(case.legacy(), p.geturl(), model, False, BUDGET, True,
                                         preserve_seeds=case.preserve)
        except (OSError, RuntimeError, ValueError) as exc:
            result = {"case": case.id, "tools": [], "seconds": None, "independent_checks": [],
                      "passed": False, "error": f"{type(exc).__name__}: {str(exc)[:150]}"}
        live_ok = (any(workspace_output.script_run_artifact(x["command"]) == case.artifact
                       and x["returncode"] == 0 and not x["error"]
                       and any(line.strip() == case.live_stdout for line in x["stdout"].splitlines())
                       for x in live)
                   if case.live_stdout else not live and "terminal" not in result["tools"])
        row = {
            **result, "id": case.id, "category": "workspace", "workflow": case.workflow,
            "transport": "voice_api", "live_terminal": live,
            "live_expected_stdout": case.live_stdout or None,
            "live_check_passed": bool(live_ok), "passed": bool(result["passed"] and live_ok),
        }
        rows.append(row)
        emit(row)
    return rows
