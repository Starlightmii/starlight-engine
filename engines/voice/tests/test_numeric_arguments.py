"""Numeric tool protocol checks; all execution endpoints are isolated doubles."""
import hashlib
import json

import pytest

from brain import host_sessions as H, task_runtime, universal as U
from desktop import access
from test_universal_agent import Fake, call, final, generate, isolated


@pytest.fixture(autouse=True)
def no_process_effects(monkeypatch):
    U.reset_meta()
    monkeypatch.setattr(U, "experimental_plans", lambda: False)
    monkeypatch.setattr(H, "start", lambda *a, **kw: pytest.fail("unexpected host process start"))
    monkeypatch.setattr(H, "control", lambda *a, **kw: pytest.fail("unexpected host process control"))


def arguments(tool, field, value):
    if tool == "process":
        args = {"action": "output", "job_id": "a" * 12} if field in ("cursor", "limit") else {
            "action": "start", "command": "printf numeric-fixture"}
    elif tool == "workspace_process":
        args = {"action": "status", "job_id": "b" * 12} if field == "wait_ms" else {
            "action": "start", "command": "printf numeric-fixture"}
    elif tool == "memory":
        args = {"action": "temporary", "text": "fixture"}
    else:
        args = {"action": "create", "steps": ["first", "second"]}
    return {**args, field: value}


@pytest.mark.parametrize("tool,field,value", [
    ("process", "timeout", 0),
    ("process", "timeout", 86400),
    ("process", "wait_ms", 0),
    ("process", "wait_ms", 2000),
    ("process", "limit", 64),
    ("process", "limit", 65536),
    ("process", "cursor", 0),
    ("process", "cursor", 1_000_001),
    ("process", "cursor", 2 ** 80 + 1),
    ("workspace_process", "timeout", 1),
    ("workspace_process", "timeout", 120),
    ("workspace_process", "wait_ms", 0),
    ("workspace_process", "wait_ms", 2000),
    ("memory", "minutes", 1),
    ("memory", "minutes", 1440),
])
def test_declared_integer_boundaries(tool, field, value):
    args = arguments(tool, field, value)
    assert U.validate(tool, args) == args


@pytest.mark.parametrize("tool,field,value,minimum,maximum", [
    ("process", "timeout", -1, 0, 86400),
    ("process", "timeout", 86401, 0, 86400),
    ("process", "wait_ms", -1, 0, 2000),
    ("process", "wait_ms", 2001, 0, 2000),
    ("process", "limit", 63, 64, 65536),
    ("process", "limit", 65537, 64, 65536),
    ("process", "cursor", -1, 0, None),
    ("workspace_process", "timeout", 0, 1, 120),
    ("workspace_process", "timeout", 121, 1, 120),
    ("memory", "minutes", 1441, 1, 1440),
])
def test_out_of_range_error_names_actual_field_and_bounds(tool, field, value, minimum, maximum):
    with pytest.raises(ValueError) as raised:
        U.validate(tool, arguments(tool, field, value))
    message = str(raised.value)
    assert tool + "." + field in message
    assert "integer" in message and str(minimum) in message
    if maximum is not None:
        assert str(maximum) in message
    assert raised.value.error_code == "invalid_numeric_argument"
    assert raised.value.stage == "validation"
    assert raised.value.execution_started is False


@pytest.mark.parametrize("value,kind", [
    (True, "boolean"),
    (False, "boolean"),
    (None, "null"),
    ("private-number-string", "string"),
    ([], "array"),
    ({}, "object"),
    (1.25, "fractional"),
    (float("nan"), "non-finite"),
    (float("inf"), "non-finite"),
    (float("-inf"), "non-finite"),
])
def test_invalid_numeric_types_are_rejected_without_echoing_other_arguments(value, kind):
    args = {"action": "start", "command": "PRIVATE_COMMAND_MUST_NOT_BE_LOGGED", "wait_ms": value}
    with pytest.raises(ValueError) as raised:
        U.execute("process", args, None, "moonlight")
    message = str(raised.value)
    assert "process.wait_ms" in message and kind in message
    assert "0" in message and "2000" in message
    assert "PRIVATE_COMMAND" not in message and "private-number-string" not in message
    assert raised.value.execution_started is False


@pytest.mark.parametrize("field,value", [
    ("timeout", 0.0),
    ("timeout", 86400.0),
    ("wait_ms", 2000.0),
    ("cursor", 1_000_001.0),
    ("cursor", float(2 ** 53 - 1)),
])
def test_integral_json_numbers_normalize_without_mutating_the_call(field, value):
    args = arguments("process", field, value)
    checked = U.validate("process", args)
    assert type(checked[field]) is int and checked[field] == value
    assert type(args[field]) is float
    assert type(U.canonical_args("process", args)[field]) is int


@pytest.mark.parametrize("value", [float(2 ** 53), float(2 ** 53 + 2), 1e30])
def test_large_float_requires_an_exact_integer_literal(value):
    with pytest.raises(ValueError) as raised:
        U.validate("process", arguments("process", "cursor", value))
    assert "process.cursor" in str(raised.value)
    assert "integer literal" in str(raised.value)
    assert raised.value.execution_started is False


def test_integer_conversion_never_clamps_to_schema_bounds():
    with pytest.raises(ValueError) as raised:
        U.validate("process", arguments("process", "wait_ms", 2001.0))
    assert "process.wait_ms" in str(raised.value) and "2000" in str(raised.value)


def test_cursor_above_old_hidden_limit_reaches_output_control(monkeypatch):
    captured = []
    def control(action, job_id="", chars="", wait_ms=1000, cursor=0, limit=12000):
        captured.append((action, job_id, cursor, limit))
        return {"environment": "host", "job_id": job_id, "cursor": cursor, "output": ""}
    monkeypatch.setattr(H, "control", control)
    U.reset_meta()
    result = U.execute("process", {
        "action": "output", "job_id": "a" * 12, "cursor": 1_000_001, "limit": 64,
    }, None, "moonlight")
    assert result["cursor"] == 1_000_001
    assert captured == [("output", "a" * 12, 1_000_001, 64)]


@pytest.mark.parametrize("constrained", [False, True])
def test_constrained_plan_zero_budget_rule_is_preserved(monkeypatch, constrained):
    monkeypatch.setattr(U.plan_review, "constrained_enabled", lambda: constrained)
    args = arguments("task_plan", "max_steps", 0)
    if constrained:
        assert U.validate("task_plan", args)["max_steps"] == 0
    else:
        with pytest.raises(ValueError) as raised:
            U.validate("task_plan", args)
        assert "task_plan.max_steps" in str(raised.value) and "1" in str(raised.value)


def test_process_numeric_schema_explains_units():
    properties = U.BY_NAME["process"]["properties"]
    assert "seconds" in properties["timeout"]["description"]
    assert "milliseconds" in properties["wait_ms"]["description"]
    assert "byte" in properties["cursor"]["description"].lower()
    assert "bytes" in properties["limit"]["description"]
    workspace = U.BY_NAME["workspace_process"]["properties"]
    assert "seconds" in workspace["timeout"]["description"]
    assert "milliseconds" in workspace["wait_ms"]["description"]


def completed_start(captured):
    def start(command, cwd=".", timeout=0, wait_ms=1000, cancelled=lambda: False):
        assert task_runtime.current() is not None and task_runtime.current().opened
        assert type(timeout) is int and type(wait_ms) is int
        captured.append({"command": command, "cwd": cwd, "timeout": timeout, "wait_ms": wait_ms})
        return {"environment": "host", "job_id": "c" * 12, "status": "completed",
                "running": False, "returncode": 0, "output": "numeric fixture",
                "verified": True}
    return start


def test_native_loop_can_correct_a_rejected_argument_before_one_dispatch(monkeypatch, tmp_path):
    access.set_mode("system")
    captured = []
    monkeypatch.setattr(H, "start", completed_start(captured))
    command = "printf numeric-fixture"
    model = Fake(
        call("process", {"action": "start", "command": command, "wait_ms": 3000}, "invalid"),
        call("process", {"action": "start", "command": command, "wait_ms": 0}, "corrected"),
        final("The bounded test process completed."),
    )
    generate(monkeypatch, tmp_path, model, "Run this process once and inspect its result.")
    error = json.loads(model.requests[1][0][-1]["content"])
    assert error["stage"] == "validation" and error["execution_started"] is False
    assert error["error_code"] == "invalid_numeric_argument"
    assert "process.wait_ms" in error["error"] and "2000" in error["error"]
    assert captured == [{"command": command, "cwd": ".", "timeout": 0, "wait_ms": 0}]
    with task_runtime.Store().connect() as db:
        rows = db.execute("SELECT status,receipt FROM operations WHERE tool='process' ORDER BY started").fetchall()
    assert [row["status"] for row in rows] == ["error", "completed"]
    refused = json.loads(rows[0]["receipt"])
    assert refused["execution_started"] is False and refused["stage"] == "validation"
    assert "job_id" not in refused


def test_equivalent_integral_representations_share_one_process_effect(monkeypatch, tmp_path):
    access.set_mode("system")
    captured = []
    monkeypatch.setattr(H, "start", completed_start(captured))
    command = "printf numeric-fixture"
    normalized = {"action": "start", "command": command, "timeout": 1, "wait_ms": 0}
    model = Fake(
        call("process", {**normalized, "timeout": 1.0, "wait_ms": 0.0}, "first"),
        call("process", normalized, "same"),
        final("The process completed once."),
    )
    generate(monkeypatch, tmp_path, model, "Run this process once.")
    assert len(captured) == 1 and captured[0]["timeout"] == 1
    assert U.last_meta()["tool_calls"] == 1 and U.last_meta()["reused_results"] == 1
    with task_runtime.Store().connect() as db:
        rows = db.execute("SELECT args_hash FROM operations WHERE tool='process'").fetchall()
    assert len(rows) == 1
    expected = hashlib.sha256(json.dumps(normalized, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    assert rows[0]["args_hash"] == expected


def decode_numeric_literal(field, literal):
    packet = call("process", {}, "wire")
    packet["message"]["tool_calls"][0]["function"]["arguments"] = (
        '{"action":"start","command":"printf numeric-fixture","'
        + field + '":' + literal + '}'
    )
    return U._decode_calls(packet["message"], {"process"}, set())[0][2]


@pytest.mark.parametrize("literal", ["1e-400", "1.0000000000000001", "0.99999999999999999"])
def test_wire_fraction_cannot_round_into_an_integer_before_validation(literal):
    args = decode_numeric_literal("timeout", literal)
    with pytest.raises(ValueError) as raised:
        U.execute("process", args, None, "moonlight")
    assert "process.timeout" in str(raised.value) and "fractional" in str(raised.value)
    assert raised.value.execution_started is False


@pytest.mark.parametrize("literal,expected", [("1.0", 1), ("1e3", 1000), ("0e-400", 0)])
def test_exact_integral_wire_numbers_keep_their_value(literal, expected):
    args = U.validate("process", decode_numeric_literal("timeout", literal))
    assert type(args["timeout"]) is int and args["timeout"] == expected


def test_wire_fraction_rejection_remains_serializable_before_dispatch():
    args = decode_numeric_literal("timeout", "1e-400")
    # The runtime hashes/cache-keys decoded arguments before validation.
    json.dumps(U.canonical_args("process", args), sort_keys=True)
    with pytest.raises(ValueError) as raised:
        U.validate("process", args)
    assert raised.value.stage == "validation"
