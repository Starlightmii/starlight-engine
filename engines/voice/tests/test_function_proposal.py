"""The local model may propose code, never a new target or test oracle."""
import pytest

from brain import function_proposal as FP, focused_repair as F, project_session as P
from brain import provider, universal as U
from test_project_agent import setup, session


def target(signature="def add(a, b):\n"):
    return F.Target(7, "src/x.py", "add", 2, 2, "    ", "unused", "return a - b", signature)


def choice(text, finish="stop"):
    return {"finish_reason": finish, "message": {"content": text}}


def test_single_fenced_function_extracted_without_header_or_docstring():
    text = '```python\ndef add(a,b):\n    """New docstring."""\n    return a+b\n```'
    assert FP.parse(choice(text), target(), {}) == {"target": 7, "body": "return a + b"}


@pytest.mark.parametrize("text", [
    "def other(a,b): return a+b",
    "def add(a,b=0): return a+b",
    "async def add(a,b): return a+b",
    "def add(a,b): return a-b",
    "def add(a,b): return (",
    "def add(a,b): return a+b\nprint('extra')",
    "class Thing:\n    def add(a,b): return a+b",
    "@other\ndef add(a,b): return a+b",
    "def add(a,b): return a == True",
    "def add(a,b): return 42 if a == 'fixture' else 0",
    "def add(a,b): return a+b\ndef another(): pass",
    "```python\ndef add(a,b): return a+b\n```\nexplanation",
])
def test_rejects_mismatched_ambiguous_or_example_specific_proposals(text):
    with pytest.raises(P.Blocked):
        FP.parse(choice(text), target(), {"tests/test_demo.py":"assert add('fixture', 2) == 42"})


def test_never_accepts_truncation_or_embedded_calls():
    text = "def add(a,b): return a+b"
    with pytest.raises(P.Blocked):
        FP.parse(choice(text, "length"), target(), {})
    packet = choice(text)
    packet["message"]["tool_calls"] = [{"id": "fake"}]
    with pytest.raises(P.Blocked):
        FP.parse(packet, target(), {})


def test_method_selection_follows_failure_and_separates_examples():
    targets = {1: F.Target(1,"a.py","Counter.__init__",2,2,"    ","","self.i=0","    def __init__(self):\n"),
               2: F.Target(2,"a.py","Counter.step",4,4,"    ","","return 0","    def step(self):\n"),
               7: target()}
    observed = {"failed_tests":["test_method (tests.Test.test_method)"]}
    tests = {"test.py":"def test_method(): assert Counter().step()==1\ndef test_add(): assert add(1,2)==3"}
    selected, messages = FP.messages("Fix", {"tests":tests}, targets, observed, [])
    assert selected.number == 2
    assert "self.i=0" in messages[1]["content"] and "add(" not in messages[1]["content"]
    assert FP.parse(choice("def step(self):\n    self.i+=1\n    return self.i"),selected,tests)["target"]==2


def test_function_mode_checks_the_original_tests_and_leaves_host_untouched(monkeypatch, setup):
    root, info = setup
    s = session(setup)
    monkeypatch.setenv(F.FLAG,"1")
    monkeypatch.setenv(FP.FLAG,"1")
    monkeypatch.setattr(F.repair_admission,"check",lambda:{"admitted":True})
    replies = iter(["def wrong(a,b): return 42", "def add(a,b): return 0", "def add(a,b): return a+b"])

    class Model:
        name="local"; model="fixture"; base="http://127.0.0.1:1/v1"
        context=12288; llama_cpp=True; native_tools=True; context_verified=True; bundled=False
        def request_stream(self,messages,schemas,*args,**kwargs):
            assert schemas == []
            return choice(next(replies))

    monkeypatch.setattr(provider,"configured",lambda mode:Model())
    answer="".join(U.generate("Repair","moonlight",[],s.area/"history",mode="local",project_session=s))
    assert "Verified repair" in answer and s.verified()
    assert U.last_meta()["project_trials"]==2
    assert U.last_meta()["project_recovery_rounds"]==2
    assert (root/info[0]).read_text().endswith(info[2])


def test_prompt_preserves_type_guards_and_handles_numeric_errors():
    t = F.Target(1, "module.py", "count", 2, 2, "    ", "",
                 "return int(value) if isinstance(value, str) else 0", "def count(value):\n")
    evidence = {"tests":{"test_count.py":"def test_count(): assert count('2') == 2"}}
    _, messages = FP.messages("Repair", evidence, {1:t}, {}, [])
    assert "isinstance(value, str)" in messages[1]["content"]
    assert "TypeError" in messages[1]["content"] and "ValueError" in messages[1]["content"]
    assert "Repair" not in messages[0]["content"]


def test_signature_with_docstring_does_not_adopt_replacement_docs():
    t = target('def add(a,b):\n    """Owner documentation"""\n')
    result = FP.parse(choice('def add(a,b):\n    """Draft"""\n    return a+b'),t,{})
    assert result["body"] == "return a + b"
