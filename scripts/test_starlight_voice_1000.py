"""Verifiable coverage for the 1,000-case runner and artifact boundaries."""
from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import pytest

import eval_agent_workflows as old_runner
import starlight_voice_1000 as runner
from starlight_1000_cases import CASES


def test_catalog_interleaves_40_families_with_independent_criteria():
    counts=Counter(c.family for c in CASES)
    assert len(counts)==40 and set(counts.values())=={25}
    assert len({c.key for c in CASES})==len({c.prompt for c in CASES})==1000
    assert set(Counter(c.category for c in CASES).values())=={200,250,300}
    assert all(c.checks or (c.strict_reply and c.expected) for c in CASES)
    assert all(len(cmd)<=4000 for c in CASES for cmd,_ in c.checks)


def test_artifact_reader_does_not_follow_workspace_links_or_read_special_files(tmp_path):
    root=tmp_path/"space"
    root.mkdir()
    outside=tmp_path/"outside"
    outside.mkdir()
    (outside/"secret").write_text("synthetic marker")
    (root/"good").write_text("ok")
    (root/"link").symlink_to(outside/"secret")
    (root/"linkdir").symlink_to(outside, target_is_directory=True)
    os.link(outside/"secret",root/"hard")
    os.mkfifo(root/"fifo")
    (root/"binary").write_bytes(b"\xff")
    (root/"huge").write_bytes(b"a"*33)
    assert old_runner.safe_artifact_text(root,"good")=="ok"
    for name in ("/etc/passwd","../outside/secret","link","linkdir/secret","hard","fifo","binary","huge","missing"):
        assert old_runner.safe_artifact_text(root,name,limit=32) is None


def test_journal_counts_retries_separately_and_resumes(tmp_path):
    p=tmp_path/"test.journal"
    spec={"retry_limit":1,"suite_sha256":"fixture"}
    key=CASES[0].key
    with runner.open_regular(p) as f:
        j=runner.Ledger(f,spec)
        j.start(key,0)
        j.finish(key,0,{"passed":False,"seconds":1})
        assert not j.done(key)
    with runner.open_regular(p) as f:
        j=runner.Ledger(f,spec)
        j.start(key,1)
        j.finish(key,1,{"passed":True,"seconds":2})
        report=j.report()
        assert (report["first_pass"],report["recovered"],report["passed"],report["attempts"],report["completed"])==(0,1,1,2,1)
    with runner.open_regular(p) as f:
        with pytest.raises(RuntimeError,match="options or source changed"):
            runner.Ledger(f,{**spec,"suite_sha256":"new"})
    with runner.open_regular(p) as f:
        assert runner.Ledger(f,spec).done(key)


def test_interrupted_attempt_is_counted_once_without_losing_other_results(tmp_path):
    p=tmp_path/"test.journal"
    spec={"retry_limit":1,"suite_sha256":"fixture"}
    key=CASES[0].key
    with runner.open_regular(p) as f:
        j=runner.Ledger(f,spec)
        j.start(key,0)
        f.seek(0,os.SEEK_END)
        f.write(b'{"torn"')
    with runner.open_regular(p) as f:
        j=runner.Ledger(f,spec)
        assert j.result(key,0)["interrupted"] and not j.done(key)
        j.start(key,1)
        j.finish(key,1,{"passed":False,"seconds":2})
        assert j.done(key)
    with runner.open_regular(p) as f:
        assert runner.Ledger(f,spec).report()["attempts"]==2


def test_retry_feedback_never_extracts_untrusted_prior_content():
    text=runner.feedback({"answer":"untrusted model output", "artifact_ok":False,
                          "independent_checks":[{"returncode":0,"actual":"untrusted terminal text"}]})
    assert "unchanged" in text and "spacing" in text
    assert "untrusted" not in text


def test_real_sandbox_probe_and_html_oracle(tmp_path):
    from brain import workspace as w
    runner.isolation_probe()
    page=next(c for c in CASES if c.key=="html-landmarks-01")
    with patch.dict(os.environ,{"XDG_DATA_HOME":str(tmp_path)}):
        w.write("index.html","<title>Stellar 701</title><header></header><main><h1>case-01</h1></main><footer></footer>")
        command,expected=page.checks[0]
        result=w.shell(command,timeout=8)
        assert result["returncode"]==0 and result["output"].strip()==expected
        w.edit("index.html","case-01","wrong")
        assert w.shell(command,timeout=8)["returncode"]!=0



def test_nested_pair_grades_both_files_not_the_implementation_tool():
    case = next(c for c in CASES if c.key == "file-nested-pair-01")
    assert case.tools == ()
    assert len(case.checks) == 2
    assert "out/id.txt" in case.checks[0][0] and "out/label.txt" in case.checks[1][0]
    assert next(c for c in CASES if c.key == "file-replace-01").tools == ("edit_file",)
    assert next(c for c in CASES if c.key == "file-tsv-01").tools == ()
