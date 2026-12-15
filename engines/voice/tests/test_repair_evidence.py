"""Offline repair protocol checks. Project code is never run outside Bubblewrap."""
import pytest

from brain import focused_repair as F, function_proposal as FP, project_session as P
from brain import provider, sandbox_runner, universal as U
from test_project_agent import setup, session
from test_universal_agent import call


def target(number, path, name="convert", body="return value - 1"):
    return F.Target(number, path, name, 2, 2, "    ", "", body, f"def {name}(value):\n")


@pytest.mark.parametrize("imports,expr", [
    ("from current.units import convert as compute", "compute(10)"),
    ("import current.units as units", "units.convert(10)"),
    ("import current.units", "current.units.convert(10)"),
    ("from current import units", "units.convert(10)"),
])
def test_same_name_uses_qualified_failure_and_import(imports, expr):
    tests = {
        "tests/test_old.py": "from old.units import convert\nclass Tests:\n    def test_units(self): assert convert(2)==1",
        "tests/nested/test_now.py": f"{imports}\nclass Tests:\n    def test_units(self): assert {expr}==11",
    }
    candidates = {1: target(1, "old/units.py"), 2: target(2, "src/current/units.py")}
    observed = {"failed_tests": ["test_units (nested.test_now.Tests.test_units)"]}
    selected, examples = FP.select(candidates, tests, observed, [])
    assert selected.number == 2
    assert "11" in examples and "convert(2)" not in examples


def test_retry_shows_current_and_rejected_body_with_distinct_evidence():
    t = target(1, "current/units.py")
    tests = {"tests/test_math.py": """
class Tests:
    def test_zero(self): assert convert(0) == 0
    def test_one(self): assert convert(1) == 2
"""}
    failure = "test_one (test_math.Tests.test_one)"
    observed = {"test_ids": [failure, "test_zero (test_math.Tests.test_zero)"],
                "failed_tests": [failure], "stderr": "AssertionError: 0 != 2\nFAILED (failures=1)"}
    previous = [{"target": 1, "body": "return value * 3",
                 "stderr": "AssertionError: 3 != 2\nFAILED (failures=1)"},
                {"target": 1, "error": "Unexpected decorator"}]
    _, messages = FP.messages("repair", {"tests": tests}, {1: t}, observed, previous)
    prompt = messages[1]["content"]
    assert t.body in prompt and "return value * 3" in prompt
    assert "0 != 2" in prompt and "3 != 2" in prompt and "Unexpected decorator" in prompt
    assert prompt.index("# FAIL test_one") < prompt.index("# KEEP test_zero")
    assert "FAILED (failures=1)" not in prompt
    assert t.body not in messages[0]["content"]


def test_partial_repair_keeps_new_body_and_explains_type_boundary():
    t = target(1, "account.py", "is_id", "return isinstance(value, int) and value > 0")
    tests = {"test_user.py": "def test_flags(): assert not is_id(True)"}
    _, messages = FP.messages("fix", {"tests": tests}, {1: t}, {"failed_tests": ["test_flags"]}, [])
    assert t.body in messages[1]["content"]
    assert "bool is a subclass of int" in messages[1]["content"]


def test_retry_reconsiders_another_failing_target():
    candidates = {1: target(1, "a.py", "first"), 2: target(2, "b.py", "second")}
    tests = {"tests/test_demo.py": """
def test_a(): assert first(1)
def test_b(): assert first(2)
def test_c(): assert second(2)
"""}
    observed = {"failed_tests": ["test_a", "test_b", "test_c"]}
    assert FP.select(candidates, tests, observed, [])[0].number == 1
    assert FP.select(candidates, tests, observed, [{"target": 1}] * 3)[0].number == 2


def result(stderr, rc=1, stdout=""):
    return dict(stdout=stdout, stderr=stderr, returncode=rc, limited=False,
                cancelled=False, timed_out=False, duration_ms=1)


DENIED = result("bwrap: loopback: Failed to create NETLINK_ROUTE socket: Operation not permitted\n")
FAIL = result("test_add (test_logic.MathTests.test_add) ... FAIL\n"
              "test_zero (test_logic.MathTests.test_zero) ... ok\n"
              "AssertionError: 1 != 7\nRan 2 tests in 0.001s\nFAILED (failures=1)\n")
PASS = result("test_add (test_logic.MathTests.test_add) ... ok\n"
              "test_zero (test_logic.MathTests.test_zero) ... ok\n"
              "Ran 2 tests in 0.001s\nOK\n", rc=0)


@pytest.mark.parametrize("packet,expected", [
    (DENIED, "denied"),
    (result("prlimit: failed to set limits on PRIVATE"), "resource limits"),
    (result("", 0, "wrong banner"), "readiness"),
    (dict(DENIED, limited=True), "readiness"),
    (result("", 0, "STARLIGHT_SANDBOX_READY\n"), None),
])
def test_probe_is_bounded_and_does_not_publish_stderr(monkeypatch, packet, expected):
    calls = []
    def run(root, command, timeout):
        calls.append(command)
        assert timeout == 5 and command[0] == "/usr/bin/python3"
        return dict(packet)
    monkeypatch.setattr(sandbox_runner, "run", run)
    message = sandbox_runner.probe()
    assert len(calls) == 1
    if expected:
        assert expected in message and "PRIVATE" not in message
    else:
        assert message is None


def drive(monkeypatch, s, packets, *, focused=True):
    """Feed canned launcher receipts to the real registry, journal and repair loop."""
    monkeypatch.setenv(F.FLAG, "1" if focused else "0")
    monkeypatch.setenv(FP.FLAG, "1")
    monkeypatch.setattr(F.repair_admission, "check", lambda: {"admitted": True})
    runs, prompts = [], []
    replies = iter(packets)
    def run(work, command, **kwargs):
        runs.append((work / "src/math_ops.py").read_text())
        return dict(next(replies))
    monkeypatch.setattr(sandbox_runner, "run", run)

    class Local:
        name = "local"
        model = "fixture"
        base = "http://127.0.0.1:1/v1"
        context = 12288
        llama_cpp = native_tools = context_verified = True
        bundled = False
        def request_stream(self, messages, schemas, *a, **kw):
            prompts.append(messages[1]["content"])
            if not focused:
                return call("project_test", {}, "check")
            return {"finish_reason": "stop", "message": {"content": "def add(a,b): return a+b"}}
    monkeypatch.setattr(provider, "configured", lambda mode: Local())
    answer = "".join(U.generate("repair", "moonlight", [], s.area / "history",
                                mode="local", project_session=s))
    return answer, prompts, runs


@pytest.mark.parametrize("focused", [True, False])
def test_launcher_failure_ends_turn_before_any_edit(monkeypatch, setup, focused):
    s = session(setup)
    answer, prompts, runs = drive(monkeypatch, s, [DENIED], focused=focused)
    assert "Bubblewrap" in answer and "NETLINK" not in answer
    assert len(runs) == 1 and len(prompts) == (0 if focused else 1)
    assert not s.changed() and not s.state["first_test"]
    assert not U.last_meta()["project_verified"] and U.last_meta()["project_infrastructure_error"]


def test_blocked_trial_stops_and_can_be_retried_by_explicit_resume(monkeypatch, setup):
    root, info = setup
    s = session(setup)
    answer, prompts, runs = drive(monkeypatch, s, [FAIL, DENIED])
    assert "Bubblewrap" in answer and len(runs) == 2 and len(prompts) == 1
    assert "1 != 7" in prompts[0] and "return a - b" in prompts[0]
    assert not s.changed() and s.state["focused_trials"][-1]["status"] == "blocked"
    reopened = P.Session.reopen(s.id, ("inspect", "edit", "run"))
    answer, prompts, runs = drive(monkeypatch, reopened, [FAIL, PASS, PASS])
    assert reopened.verified() and len(runs) == 3 and len(prompts) == 1
    assert runs[1] == runs[2] and "return a + b" in runs[2]
    assert (root / info[0]).read_text().endswith(info[2])


def test_interrupted_final_verification_does_not_claim_success(monkeypatch, setup):
    s = session(setup)
    answer, prompts, runs = drive(monkeypatch, s, [FAIL, PASS, DENIED])
    assert "Bubblewrap" in answer and len(runs) == 3 and len(prompts) == 1
    assert s.changed() and not s.verified() and not U.last_meta()["project_verified"]
    with pytest.raises(P.Blocked):
        s.apply()


def test_body_splice_preserves_physical_lines_docstring_and_nearby_code(setup):
    root, info = setup
    path = root / info[0]
    source = ('metadata = "one\u2028two"\n\n'
              'def add(a, b):\n    """User docs."""\n    return a - b\n\n'
              'def other(a, b):\n    return a - b\n')
    path.write_text(source)
    s = session(setup)
    targets, _, _ = F.collect_targets(s)
    assert targets[0].symbol == "add"
    after = F.replacement(targets[0], s.current(info[0]), "return a + b")
    assert after.decode() == source.replace("return a - b", "return a + b", 1)


def test_shared_docstring_and_statement_line_is_never_replaced(setup):
    root, info = setup
    source = ('def add(a, b):\n    """Owner docs."""; return a - b\n\n'
              'def helper(a, b):\n    return a - b\n')
    (root / info[0]).write_text(source)
    targets, _, _ = F.collect_targets(session(setup))
    assert [row.symbol for row in targets] == ["helper"]


def test_candidate_cannot_change_an_adjacent_definition(setup):
    from dataclasses import replace
    root, info = setup
    source = 'def add(a, b):\n    return a - b\n\ndef helper():\n    return 12\n'
    (root / info[0]).write_text(source)
    s = session(setup)
    targets, _, _ = F.collect_targets(s)
    wrong_range = replace(targets[0], end=targets[1].end)
    with pytest.raises(P.Conflict):
        F.replacement(wrong_range, s.current(info[0]), "return a + b")
    assert not s.changed()


def test_trial_rejects_change_to_multiline_literal_during_reindent(setup):
    s = session(setup)
    targets, _, _ = F.collect_targets(s)
    with pytest.raises(P.Blocked, match="outside the observed"):
        F.replacement(targets[0], s.current(setup[1][0]), 'return """line one\nline two"""')


def test_multiple_failures_have_separate_diagnostics():
    candidates = {1: target(1, "a.py", "first"), 2: target(2, "b.py", "second")}
    tests = {"tests/test_demo.py": """
from a import first as do_first
from b import second
def test_a(): assert do_first(1)
def test_b(): assert second(2)
"""}
    observed = {"failed_tests": ["test_a", "test_b"],
                "stderr": "FAIL: test_a (A.test_a)\nAssertionError: first failed\n"
                          "FAIL: test_b (B.test_b)\nAssertionError: second failed\n"}
    selected, messages = FP.messages("repair", {"tests": tests}, candidates, observed, [])
    prompt = messages[1]["content"]
    assert selected.number == 1 and "from a import first as do_first" in prompt
    assert "AssertionError: first failed" in prompt and "second failed" not in prompt
    assert "from b import second" not in prompt


def test_uncollected_example_never_labelled_as_passing():
    tests = {"tests/test_units.py": """
class Units:
    def test_current(self): assert convert(10) == 11
    def test_disabled(self): assert convert(10) == 44
"""}
    ident = "test_current (test_units.Units.test_current)"
    _, examples = FP.select({1: target(1, "units.py")}, tests,
                            {"test_ids": [ident], "failed_tests": [ident]}, [])
    assert "11" in examples and "44" not in examples
