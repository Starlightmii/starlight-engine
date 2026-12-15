import json
import pytest
from brain import memory,agent,prompt
import local_inference as L

@pytest.mark.parametrize("question",[
    "what i sadi before","What I said before.","What did I say before?",
    "What did I just say?","Do you remember what I said earlier?",
    "Tell me what I said before","What was my last message?",
    "repeat my last question","Moonlight, what did I tell you earlier?"
])
def test_recent_query_variants(question):
    assert memory.is_recent_query(question)

@pytest.mark.parametrize("question",["What did I say about my project?","What is my favorite color?","Remember that I use Linux."])
def test_topic_queries_are_not_literal_recall(question):
    assert not memory.is_recent_query(question)

def test_legacy_actual_previous_user_words_without_model(tmp_path,monkeypatch):
    # LLM-driven recall is tested through the universal memory tool.
    monkeypatch.setenv("STARLIGHT_AGENT_MODE", "legacy")
    path=tmp_path/"conversations.jsonl"
    rows=[
        {"persona":"moonlight","user":"The workshop starts tomorrow.","assistant":"Okay."},
        {"persona":"moonlight","user":"what i sadi before","assistant":"I don't have access to your past conversations."},
        {"persona":"zero_two","user":"What did I say before?","assistant":"Unknown"},
        {"persona":"zero_two","user":"Private visitor message.","assistant":"Okay.","meta":{"speaker":"other"}},
    ]
    path.write_text("".join(json.dumps(row)+"\n" for row in rows))
    def fail(*a,**k):raise AssertionError("Model must not generate literal recall")
    monkeypatch.setattr(L,"complete",fail)
    monkeypatch.setattr(L,"stream",fail)
    for persona in ("moonlight","zero_two"):
        answer="".join(agent.generate("unused","what i sadi before",persona,[],path))
        assert '"The workshop starts tomorrow."' in answer
        assert "don't have access" not in answer
    assert "don't have access" not in str(memory.recent_history(path,"moonlight"))
    assert "workshop" not in "".join(agent.generate("unused","what i sadi before","moonlight",[],path,speaker="other"))

def test_missing_archive_fallback(tmp_path):
    path=tmp_path/"missing"
    assert "hello" in memory.answer_recent(path,[{"role":"user","content":"hello"}])
    assert "couldn't find" in memory.answer_recent(path,[])
