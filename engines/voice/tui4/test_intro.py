"""Opening title, measured service status and workspace handoff."""
import asyncio
import base64
import zlib

import pytest

from . import fx, lightfield, theme
from .app import StarlightApp
from .pages import setup
from .test_snapshots import _patch_canned_engine


def _rows():
    return [(name, "", "done", "", None) for name in
            ("llama.cpp", "starlight asr", "conversation", "gsv_lite tts", "vad", "microphone")]


def test_intro_status_requires_measured_services_and_live_loop():
    assert fx._summary([], True)[0] == "amber"
    rows = _rows()
    assert fx._summary(rows, False)[0] == "amber"
    assert fx._summary(rows, True)[0] == "mint"
    rows[0] = ("llama.cpp", "", "fail", "", None)
    assert fx._summary(rows, True)[0] == "rose"
    rows[0] = ("llama.cpp", "", "wait", "", None)
    assert fx._summary(rows, True)[0] == "cyan"


def test_title_in_both_renderers():
    for w, h in [(144, 29), (80, 15), (40, 6), (23, 2)]:
        lines = fx._terminal_title(w, h, 2.1, theme.shell_pal(None))
        assert len(lines) == h and all(line.cell_len <= w for line in lines)
        assert any(line.plain.strip() for line in lines)
    # Widths larger than the explicit diacritic table still fill the panel.
    placeholders = lightfield._place(166, 30, 123456, "#000000")
    assert len(placeholders) == 30
    assert all(line.text.count("\U0010eeee") == 166 for line in placeholders)
    pytest.importorskip("PIL")
    pytest.importorskip("numpy")
    from .horizon import Horizon
    scene = Horizon((460, 210))
    title = scene.frame(2.1).tobytes()
    assert title == scene.frame(2.1).tobytes()
    assert title != scene.frame(.15).tobytes()
    assert title != Horizon((460, 210), rose=True).frame(2.1).tobytes()


def test_resize_live_checks_and_skip(monkeypatch):
    _patch_canned_engine(monkeypatch)
    monkeypatch.setattr(setup, "setup_done", lambda: {"completed": True})
    monkeypatch.setattr(fx, "_FROZEN", True)
    monkeypatch.setattr(fx, "boot_snapshot", lambda: (_rows(), "", True))

    async def exercise():
        app = StarlightApp(no_login=False)
        async with app.run_test(size=(144, 42)) as pilot:
            await pilot.pause(.15)
            screen = app.screen
            art = screen.query_one(fx.LaunchArt)
            checks = screen.query_one(fx.StartupChecks)
            for w, h in [(144, 42), (80, 24), (56, 19), (180, 46)]:
                await pilot.resize_terminal(w, h)
                await pilot.pause(.1)
                before = art.region
                assert before.height >= 5
                assert art._frame_size == art.size
                assert screen.query_one("#intro-keys").region.bottom <= h
                assert checks.region.y >= before.bottom
                loading = _rows()
                loading[3] = ("gsv_lite tts", "", "run", "", .5)
                screen._apply_boot(loading, "", True)
                assert "50%" in checks.render().plain
                assert max(line.cell_len for line in checks.render().split("\n")) <= w
                screen._apply_boot([], "")
                await pilot.pause(.06)
                assert art.region == before
                screen._apply_boot(_rows(), "", True)
            await pilot.press("escape")
            await pilot.pause(.12)
            assert app.screen is not screen
            assert app.query_one("#dash-main").display
            assert art._frame_job.done()

    asyncio.run(exercise())


def test_kitty_intro_round_trip():
    image = pytest.importorskip("PIL.Image")
    frame = image.new("RGB", (240, 108), "#2e5697")
    data = lightfield.KittyCanvas().upload(frame, 120, 27, rgb=True)
    assert "f=24,o=z,s=240,v=108" in data
    chunks = [part.split(";", 1)[1] for part in data.split("\033\\") if part]
    assert zlib.decompress(base64.b64decode("".join(chunks))) == frame.tobytes()


def test_click_cancels_intro_while_first_frame_is_pending(monkeypatch):
    import threading

    _patch_canned_engine(monkeypatch)
    monkeypatch.setattr(setup, "setup_done", lambda: {"completed": True})
    monkeypatch.setattr(fx, "_FROZEN", False)
    monkeypatch.setattr(fx, "boot_snapshot", lambda: (_rows(), "", True))
    entered, release = threading.Event(), threading.Event()

    def slow_frame(self, scene, size, pixels, t):
        entered.set()
        release.wait(timeout=5)
        return None, "unused"

    monkeypatch.setattr(fx.LaunchArt, "_encode", slow_frame)
    monkeypatch.setattr(lightfield.KittyCanvas, "available", lambda *_: True)

    async def exercise():
        app = StarlightApp(no_login=False)
        async with app.run_test(size=(104, 32)) as pilot:
            art = app.screen.query_one(fx.LaunchArt)
            try:
                assert await asyncio.to_thread(entered.wait, 2)
                await pilot.click("#intro-core")
                await pilot.pause(.15)
                assert not isinstance(app.screen, fx.IntroScreen)
                assert art._frame_job.cancelled()
                assert not art.canvas.sent
            finally:
                release.set()

    asyncio.run(exercise())
