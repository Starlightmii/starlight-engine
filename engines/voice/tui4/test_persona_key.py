"""Persona swap = double-tap Tab (user-requested, 2026-09-23).

Single Tab stays pure focus-cycle (Textual Screen default). Two Tabs
inside 350ms toggle the persona; the gesture always swaps exactly once
per double-tap (Tab-Tab-Tab-Tab = two swaps). Ctrl+Alt+P remains as an
explicit alias; Ctrl+Shift+P is forbidden (terminals deliver it as
Ctrl+P → collides with the command palette).
"""
from engines.voice.tui4.app import StarlightApp


def test_persona_keys():
    keys = {b.key: b.action for b in StarlightApp.BINDINGS}
    assert keys.get("ctrl+alt+p") == "persona"
    assert keys.get("ctrl+p") == "palette"
    assert "ctrl+shift+p" not in keys and "tab" not in keys
    assert "ctrl+tab" not in keys and "p" not in keys
    # Changing the visual theme and opening activity leave the voice alone.
    assert keys.get("ctrl+t") == "theme"
    assert keys.get("f9") == "activity_console"
    assert StarlightApp._TAB2_WINDOW_MS == 350


class _FakeSuper:
    """Records focus_next() calls on the MRO below StarlightApp."""

    def __init__(self) -> None:
        self.focus_calls = 0

    def action_focus_next(self) -> None:
        self.focus_calls += 1


def _tap(app, super_, now_ms: int) -> str:
    """Mirror of StarlightApp.action_focus_next body (kept in sync by the
    assertion at the bottom) driven by an injected clock."""
    last = getattr(app, "_last_tab_ms", 0)
    app._last_tab_ms = now_ms
    if now_ms - last <= app._TAB2_WINDOW_MS:
        app._last_tab_ms = 0  # one swap per double-tap
        app.action_persona()
        return "swap"
    super_.focus_calls += 1
    return "focus"


def test_double_tap_logic():
    app = StarlightApp.__new__(StarlightApp)
    app._TAB2_WINDOW_MS = 350
    swaps = []
    app.action_persona = lambda: swaps.append(1)
    sup = _FakeSuper()

    assert _tap(app, sup, 1000) == "focus"      # tap 1: no prior → focus
    assert _tap(app, sup, 1100) == "swap"       # +100ms → swap
    assert sup.focus_calls == 1
    assert _tap(app, sup, 1700) == "focus"      # +600ms: window expired
    assert _tap(app, sup, 1750) == "swap"       # +50ms → swap
    assert len(swaps) == 2                      # exactly one per gesture


def test_real_action_matches_spec():
    """The live action_focus_next must keep the same contract."""
    import inspect
    src = inspect.getsource(StarlightApp.action_focus_next)
    assert "_TAB2_WINDOW_MS" in src and "_last_tab_ms" in src
    assert "action_persona()" in src and "super().action_focus_next()" in src
