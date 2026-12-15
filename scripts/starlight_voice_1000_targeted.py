"""Replay a fixed subset without modifying the frozen 1,000-case report."""
import json
import argparse
from collections import defaultdict
from pathlib import Path

import eval_agent_workflows  # installs the voice imports for the isolation probe
import starlight_voice_1000 as runner


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contracts", action="store_true", help="Run the narrower readback follow-up")
    parser.add_argument("--report", type=Path, help="Write to a new report under reports/")
    args = parser.parse_args()
    families = {"file-nested-pair", "file-toml", "html-time-article", "html-linked-app"}
    chosen = [case for case in runner.CASES if case.family in families
              and case.key.rsplit("-",1)[1] in ("01", "02", "08", "17", "25")]
    reports = runner.ROOT / "reports"
    target = reports / "starlight-voice-api-1000-repair-targeted-20261212.json"
    if args.contracts:
        selection = {
            "file-toml-01", "file-toml-23", "html-linked-app-01",
            "html-linked-app-23", "html-time-article-01", "html-time-article-23",
            "file-tsv-09", "file-tsv-21",
        }
        chosen = [case for case in runner.CASES if case.key in selection]
        target = reports / "starlight-voice-api-1000-contract-check-20261212.json"
    if args.report:
        target=args.report.absolute()
    if target.parent.resolve()!=reports.resolve() or target.suffix!=".json" or target.exists() or target.is_symlink():
        parser.error("Use a new .json report directly under reports/; old reports are not overwritten.")
    frozen = reports / "starlight-voice-api-1000-20261212.journal.jsonl"
    previous = defaultdict(list)
    with frozen.open() as source:
        for line in source:
            row = json.loads(line)
            if row["kind"] == "result":
                previous[row["case"]].append(row)
    def physically_correct(row):
        z = row["result"]
        return bool(z.get("artifact_ok") and z.get("expected_ok") and z.get("recovery_ok")
                    and not z.get("error") and z.get("answer", "").strip()
                    and len(z.get("independent_checks", [])) == 2
                    and all(c["passed"] for c in z["independent_checks"]))
    nested = {k: rows for k, rows in previous.items() if k.startswith("file-nested-pair-")}
    regrade = {
        "first": sum(any(x["attempt"] == 0 and physically_correct(x) for x in a) for a in nested.values()),
        "ever": sum(any(physically_correct(x) for x in a) for a in nested.values()),
        "total": len(nested),
    }
    runner.isolation_probe()
    print("Bubblewrap preflight passed", flush=True)
    sources = {n: runner.digest((runner.ROOT / n).read_bytes()) for n in (*runner.STATIC_FILES, "scripts/starlight_voice_1000_targeted.py")}
    rows = []
    def save():
        runner.atomic_write_json(target, dict(total=len(chosen), complete=len(rows) == len(chosen),
                                             nested_regrade=regrade, sources=sources, cases=rows))
    save()
    outages = 0
    for case in chosen:
        args = case, runner.DEFAULT_BASE, runner.DEFAULT_MODEL, 24
        attempts = [runner.call_case(*args)]
        if not attempts[-1]["passed"] and not attempts[-1].get("transport_error"):
            attempts.append(runner.call_case(*args, previous=attempts[-1]))
        row = dict(case=case.key, family=case.family, group="inspected" if case.key.endswith("-01") else "held-out-from-triage",
                   baseline_first=bool(previous[case.key][0]["result"]["passed"]),
                   baseline_any=any(v["result"]["passed"] for v in previous[case.key]),
                   first_pass=attempts[0]["passed"], passed=any(v["passed"] for v in attempts), attempts=attempts)
        rows.append(row)
        save()
        print({k: v for k, v in row.items() if k != "attempts"}, flush=True)
        outages = outages + 1 if attempts[-1].get("transport_error") else 0
        if outages >= 2:
            break


if __name__ == "__main__":
    main()
