"""Ctrl+Shift+P = persona swap; Tab must stay free for widget focus."""
from engines.voice.tui4.app import StarlightApp


def test_persona_key_is_ctrl_shift_p():
    keys = {b.key: b.action for b in StarlightApp.BINDINGS}
    assert keys.get("ctrl+shift+p") == "persona"
    assert "ctrl+tab" not in keys and "p" not in keys and "f9" not in keys
    assert "tab" not in keys
