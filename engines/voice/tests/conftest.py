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
    # Isolate owner state (assistant sleep/notes, wake lock, power mode,
    # autopilot) so tests never read or write the live machine's state:
    # a sleeping/locked live assistant must not change synthetic outcomes.
    for _name in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(_name, str(tmp_path / _name.lower()))
    for _mod_name, _attr in (("wake_lock", "_DEFAULT"), ("power_modes", "_DEFAULT")):
        try:
            _mod = __import__(_mod_name)
            monkeypatch.setattr(_mod, _attr, None)
        except Exception:
            pass
    try:
        from brain import self_control as _self_control
        monkeypatch.setattr(_self_control, "_MODE_CACHE", None)
    except Exception:
        pass
    monkeypatch.setenv("STARLIGHT_MEMORY_DB",
                       str(tmp_path / "hybrid-memory" / "hybrid_memory.db"))
    monkeypatch.setenv("STARLIGHT_MEMORY_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("STARLIGHT_MEMORY_ARCHIVE",
                       str(tmp_path / "conversations.jsonl"))
    monkeypatch.setenv("STARLIGHT_CONSOLIDATOR_AUTO", "0")
    monkeypatch.setenv("STARLIGHT_EMBED_DISABLE", "1")
    # Never let an isolated test write to the owner's live voice mode or POST
    # a report to the live voice service on :8760.
    try:
        import realtime_voice
        monkeypatch.setattr(realtime_voice, "MODE_FILE",
                            str(tmp_path / "voice_mode"))
    except Exception:
        pass
    try:
        from canvas import handoff
        monkeypatch.setattr(handoff, "CANVAS_RENDER_URL",
                            "http://127.0.0.1:9/canvas/render")
    except Exception:
        pass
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
