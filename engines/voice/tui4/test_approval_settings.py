"""Drive the F5 chooser against real, isolated approval preferences."""
import asyncio
import pytest

from textual.app import App
from textual.widgets import Static

from . import approval_settings
from .approval_settings import ApprovalSettings
from .approval_review import ApprovalReview
from .pages import settings
from ..desktop import access, terminal


@pytest.mark.parametrize("size", [(100, 36), (80, 24)])
def test_f5_explicit_choice_persists_and_reviews(monkeypatch, tmp_path, size):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(access, "local_override", lambda: tmp_path / "override")
    access.set_mode("ask")
    writes = []
    def post(payload):
        writes.append(payload)
        access.set_mode(payload["execution_access"])
        return {"ok": True, "status": "ok", "persisted": True, "changed": payload}
    monkeypatch.setattr(approval_settings, "post_config", post)
    pending = terminal.propose("printf owner", shell_review=True)
    monkeypatch.setattr(settings, "actions", lambda **kw: [
        ("ACCESS", "Approval mode", access.MODES[access.mode()], "edit", "desktop_access")])
    monkeypatch.setattr(settings, "_settings_refresh", lambda app: None)
    class Host(App):
        def on_mount(self):
            self.run_worker(asyncio.to_thread(settings.run, "desktop_access", app=self))

    async def exercise():
        app = Host()
        async with app.run_test(size=size) as pilot:
            await pilot.pause(.3)
            assert isinstance(app.screen, ApprovalSettings)
            assert access.mode() == "ask"  # Opening Settings is not an approval.
            await pilot.click("#access-full")
            await pilot.pause(.3)
            assert access.mode() == "system"
            assert terminal.result_status(pending["id"])["status"] == "awaiting_approval"
            assert "all approved" in app.screen.query_one("#access-status", Static).renderable.plain
            await pilot.click("#access-review")
            await pilot.pause()
            assert isinstance(app.screen, ApprovalReview)
            await pilot.click("#review-deny")
            await pilot.pause(.3)
            assert terminal.result_status(pending["id"])["status"] == "cancelled"
            await pilot.press("escape")
            await pilot.click("#access-ask")
            await pilot.pause(.3)
            assert access.mode() == "ask"
            assert writes == [{"execution_access":"system"}, {"execution_access":"ask"}]
            await pilot.click("#access-done")
            app.push_screen(ApprovalSettings())
            await pilot.pause()
            assert "Ask every time" in app.screen.query_one("#access-status", Static).renderable.plain
    asyncio.run(exercise())


def test_headless_router_cannot_cycle_into_full_access(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    access.set_mode("ask")
    monkeypatch.setattr(settings, "actions", lambda **kw: [
        ("ACCESS", "Approval mode", access.MODES[access.mode()], "edit", "desktop_access")])
    assert "F5" in settings.run("desktop_access")
    assert access.mode() == "ask"


def test_f5_incomplete_acknowledgement_never_replays(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    access.set_mode("ask")
    writes = []

    def partial(payload):
        writes.append(payload)
        return {"changed": payload, "persisted": False}

    monkeypatch.setattr(approval_settings, "post_config", partial)
    class Host(App):
        def on_mount(self):
            self.push_screen(ApprovalSettings())

    async def exercise():
        async with Host().run_test(size=(100, 36)) as pilot:
            await pilot.click("#access-full")
            await pilot.pause(.25)
            assert writes == [{"execution_access":"system"}]
            assert "unconfirmed" in str(pilot.app.screen.query_one("#access-note", Static).renderable)
            assert access.mode() == "ask"

    asyncio.run(exercise())
