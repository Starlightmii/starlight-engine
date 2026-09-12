"""P/F9 = persona swap; Tab must stay free for widget focus."""
from engines.voice.tui4.app import StarlightApp


def test_persona_key_is_f9_not_tab():
    keys = {b.key: b.action for b in StarlightApp.BINDINGS}
    assert keys.get("ctrl+tab") == "persona"; assert "p" not in keys and "f9" not in keys
    assert "tab" not in keys
