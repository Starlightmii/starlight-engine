"""Keep synthetic voice tests independent of the owner's graphical session.

Also isolate the hybrid memory database, Markdown vault mirror and conversation
archive that every test process could otherwise touch. Embeddings are disabled
by default so tests are deterministic and never load the ONNX model; vector
tests opt in or inject their own embedder.
"""
import pytest


@pytest.fixture(autouse=True)
def isolate_desktop_session_environment(monkeypatch, tmp_path):
    from desktop import session_environment
    session_environment.reset_cache()
    monkeypatch.setattr(session_environment, "_read_manager_environment", lambda: None)
    monkeypatch.setenv("STARLIGHT_MEMORY_DB",
                       str(tmp_path / "hybrid-memory" / "hybrid_memory.db"))
    monkeypatch.setenv("STARLIGHT_MEMORY_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("STARLIGHT_MEMORY_ARCHIVE",
                       str(tmp_path / "conversations.jsonl"))
    monkeypatch.setenv("STARLIGHT_CONSOLIDATOR_AUTO", "0")
    monkeypatch.setenv("STARLIGHT_EMBED_DISABLE", "1")
    try:
        import hybrid_memory
        hybrid_memory.reset_for_tests()
    except Exception:
        pass
    try:
        import memory_consolidator
        memory_consolidator.reset_for_tests()
    except Exception:
        pass
    yield
    try:
        import hybrid_memory
        hybrid_memory.reset_for_tests()
    except Exception:
        pass
    session_environment.reset_cache()
