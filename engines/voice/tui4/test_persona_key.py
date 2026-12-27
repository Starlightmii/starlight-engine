"""Persona swap = double-tap Tab (user-requested, 2026-09-23).

Single Tab stays pure focus-cycle (Textual Screen default). Two Tabs
inside 350ms toggle the persona; the gesture always swaps exactly once
per double-tap (Tab-Tab-Tab-Tab = two swaps). Ctrl+Alt+P remains as an
explicit alias; Ctrl+Shift+P is forbidden (terminals deliver it as
Ctrl+P → collides with the command palette).
"""
from .app import StarlightApp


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


def _press_tabs(monkeypatch, sequence):
    """Exercise the shipped handler without touching the engine or real time."""
    from types import SimpleNamespace
    from textual.app import App
    from . import app as module

    events = []
    app = StarlightApp.__new__(StarlightApp)
    screens = [object()]
    monkeypatch.setattr(StarlightApp, "screen_stack", property(lambda _: screens))
    monkeypatch.setattr(App, "action_focus_next", lambda _: events.append("focus"))
    monkeypatch.setattr(StarlightApp, "action_persona", lambda _: events.append("swap"))
    clock = [0.]
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    for millis, modal in sequence:
        screens[:] = [object()] * (2 if modal else 1)
        clock[0] = millis / 1000
        app.action_focus_next()
    return events


def test_double_tap_logic(monkeypatch):
    timestamps = (100, 200, 220, 570, 1000, 1351, 1450)
    assert _press_tabs(monkeypatch, [(t, False) for t in timestamps]) == [
        "focus", "swap", "focus", "swap", "focus", "focus", "swap"]


def test_modal_tab_cannot_change_voice_or_complete_a_gesture(monkeypatch):
    taps = [(1000, False), (1100, True), (1200, True), (1250, False), (1300, False)]
    assert _press_tabs(monkeypatch, taps) == ["focus"] * 4 + ["swap"]
