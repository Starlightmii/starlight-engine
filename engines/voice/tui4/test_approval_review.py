"""Drive actual review controls using isolated owner records."""
import asyncio
from textual.app import App
from textual.widgets import Static
from .activity_console import ActivityConsole
from .approval_review import ApprovalReview
from ..desktop import terminal


def test_f9_review_approve_and_deny(monkeypatch,tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME",str(tmp_path))
    a = terminal.propose("printf 'first [test]'",shell_review=True)
    b = terminal.propose("printf 'second'",shell_review=True)
    class Host(App):
        def on_mount(self):
            self.push_screen(ActivityConsole())

    async def exercise():
        app = Host()
        async with app.run_test(size=(80,24)) as pilot:
            await pilot.pause()
            await pilot.press("r")
            await pilot.pause()
            assert isinstance(app.screen, ApprovalReview)
            body = app.screen.query_one("#review-body", Static)
            assert "first [test]" in body.renderable.plain
            await pilot.click("#review-next")
            assert "second" in body.renderable.plain
            await pilot.click("#review-deny")
            await pilot.pause(.3)
            assert terminal.result_status(b["id"])["status"]=="cancelled"
            assert "first [test]" in body.renderable.plain
            await pilot.click("#review-approve")
            await pilot.pause(.3)
            assert terminal.result_status(a["id"])["status"]=="completed"
            assert not terminal.pending()
            await pilot.press("escape")
            assert isinstance(app.screen,ActivityConsole)
            await pilot.click("#ac-review")
            assert isinstance(app.screen,ApprovalReview)
            assert app.screen.query_one("#review-approve").disabled
    asyncio.run(exercise())


def test_admin_review_disables_f9_execution_and_allows_denial(monkeypatch,tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME",str(tmp_path))
    request=terminal.request_admin("service_restart","example.service")
    class Host(App):
        def on_mount(self):
            self.push_screen(ApprovalReview())

    async def exercise():
        app=Host()
        async with app.run_test(size=(100,30)) as pilot:
            await pilot.pause()
            body=app.screen.query_one("#review-body",Static).renderable.plain
            assert "Administrative proposal" in body
            assert "starlight desktop approve "+request["id"] in body
            assert app.screen.query_one("#review-approve").disabled
            assert not app.screen.query_one("#review-deny").disabled
            await pilot.click("#review-deny")
            await pilot.pause(.3)
            assert terminal.result_status(request["id"])["status"]=="cancelled"
            assert not terminal.pending()
    asyncio.run(exercise())


def test_open_admin_terminal_is_not_approval(monkeypatch,tmp_path):
    from types import SimpleNamespace
    monkeypatch.setenv("XDG_STATE_HOME",str(tmp_path))
    r=terminal.request_admin("exec","id -u")
    ident=r["id"]
    calls=[]
    monkeypatch.setattr(terminal,"_can_use_admin_tty",lambda:True)
    monkeypatch.setattr(terminal.shutil,"which",lambda name:"/fixture/"+name)
    monkeypatch.setattr(terminal.subprocess,"Popen",lambda argv,**kw:calls.append((argv,kw)) or SimpleNamespace(pid=123))
    opened=terminal.open_admin_review_terminal(ident)
    assert opened["status"]=="review_open_requested"
    assert calls[0][0]==["/fixture/kitty","--hold","--title","Starlight administrative review",
                         "/fixture/starlight","desktop","approve",ident]
    assert terminal.result_status(ident)["status"]=="awaiting_approval"
    monkeypatch.setattr(terminal,"_can_use_admin_tty",lambda:False)
    import pytest
    with pytest.raises(ValueError):
        terminal.open_admin_review_terminal(ident)
    assert len(calls)==1
    assert terminal.decide(terminal.pending()[0],False)["status"]=="cancelled"


def test_admin_button_opens_review_not_execution(monkeypatch,tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME",str(tmp_path))
    r=terminal.request_admin("exec","id -u")
    seen=[]
    monkeypatch.setattr(terminal,"open_admin_review_terminal",lambda ident:seen.append(ident))
    class Host(App):
        def on_mount(self):
            self.push_screen(ApprovalReview())
    async def exercise():
        async with Host().run_test(size=(100,30)) as pilot:
            await pilot.pause()
            assert pilot.app.screen.query_one("#review-admin-terminal").display
            assert not pilot.app.screen.query_one("#review-approve").display
            await pilot.click("#review-admin-terminal")
            await pilot.pause(.3)
            assert seen==[r["id"]]
            assert terminal.result_status(r["id"])["status"]=="awaiting_approval"
    asyncio.run(exercise())
