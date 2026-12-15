"""Keep synthetic voice tests independent of the owner's graphical session."""
import pytest


@pytest.fixture(autouse=True)
def isolate_desktop_session_environment(monkeypatch):
    from desktop import session_environment
    session_environment.reset_cache()
    monkeypatch.setattr(session_environment, "_read_manager_environment", lambda: None)
    yield
    session_environment.reset_cache()
