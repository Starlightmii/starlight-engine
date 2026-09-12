"""F9 = persona swap; Tab must stay free for widget focus."""
from engines.voice.tui4.app import StarlightApp


def test_persona_key_is_f9_not_tab():
    keys = {b.key: b.action for b in StarlightApp.BINDINGS}
    assert "f9" in keys and keys["f9"] == "persona"
    assert not any(k.split("+")[0] == "tab" for k in keys if "persona" == keys[k])
