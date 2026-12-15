"""Onboarding must never claim a failed write or make setup global."""
import asyncio
import json
import os
from pathlib import Path
from engines.voice.tui4.pages import setup
from engines.voice.tui4.app import StarlightApp

def test_per_user_path_and_atomic_marker(monkeypatch,tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME",str(tmp_path/"alice"))
    a=setup.state_path()
    monkeypatch.setattr(setup,"SETUP_STATE",str(a))
    monkeypatch.setattr(setup,"_FROZEN",False)
    assert not setup.setup_done()
    assert setup.mark_setup_done(mic=11,voice="moonlight")
    assert setup.setup_done()["completed"] is True
    assert a.stat().st_mode & 0o077 == 0
    assert not list(a.parent.glob(".setup-*"))
    monkeypatch.setenv("XDG_STATE_HOME",str(tmp_path/"bob"))
    monkeypatch.setattr(setup,"SETUP_STATE",str(setup.state_path()))
    assert not setup.setup_done()
    a.write_text("{invalid")
    monkeypatch.setattr(setup,"SETUP_STATE",str(a))
    assert not setup.setup_done()

def test_finish_error_keeps_wizard_open(monkeypatch,tmp_path):
    monkeypatch.setattr(setup,"SETUP_STATE",str(tmp_path/"setup.json"))
    monkeypatch.setattr(setup,"mark_setup_done",lambda **kw:False)
    async def run():
        app=StarlightApp(no_login=True)
        async with app.run_test(size=(150,44)) as pilot:
            app.push_screen(setup.SetupStep(5))
            await pilot.pause(.2)
            step=app.screen
            step.action_step_fwd()
            await pilot.pause(.2)
            assert app.screen is step
            assert "could not be saved" in step._message
            assert not Path(setup.SETUP_STATE).exists()
    asyncio.run(run())

def test_failed_apply_does_not_advance(monkeypatch):
    monkeypatch.setattr(setup.SetupStep,"_apply",lambda self:"✗ Offline. Retry.")
    async def run():
        app=StarlightApp(no_login=True)
        async with app.run_test(size=(150,44)) as pilot:
            app.push_screen(setup.SetupStep(2))
            await pilot.pause(.2)
            step=app.screen
            step.action_step_fwd()
            await pilot.pause(.3)
            assert step.step==2
            assert "Offline" in step._message
    asyncio.run(run())
