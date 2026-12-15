"""Spectrum rendering, monitor lifetime and interaction tests."""
import asyncio
from contextlib import nullcontext
import os
import time
from types import SimpleNamespace

import pytest

from .. import ui_data
from . import spectrum, theme
from .app import StarlightApp
from .test_interactions import click_hint
from .test_snapshots import _patch_canned_engine


def test_dynamics_track_elapsed_time_and_drop_stale_peaks():
    def rise(fps):
        model = spectrum.Analyzer()
        model.update(("live", 0, (0., 0.)), 0.)
        for i in range(1, fps+1):
            model.update(("live", i, (.5, 1.)), i/fps)
        return model
    model = rise(30)
    assert model.frame.bars == pytest.approx(rise(15).frame.bars)
    a = model.update(("live", 40, (0., 0.)), 1.08)
    b = model.update(("live", 40, (0., 0.)), 1.2)
    assert a.history == b.history
    assert a.peaks[0] > b.peaks[0] > b.bars[0] > 0
    quiet = model.update(("live", 41, (0., 0.)), 3.)
    assert quiet.state == "quiet" and quiet.bars == quiet.peaks == (0., 0.)
    stale = model.update(("stalled", 41, ()), 4.)
    assert not stale.history and not stale.bars and not stale.peaks


def test_feed_precision_and_failure(monkeypatch):
    feed = ui_data.SpectrumFeed(64, analyzer=True)
    assert "channels = mono" in feed._config
    assert "higher_cutoff_freq = 8000" in feed._config
    assert "ascii_max_range = 1000" in feed._config
    files = []

    def missing(argv, **kwargs):
        files.append(argv[-1])
        raise FileNotFoundError

    monkeypatch.setattr(ui_data.subprocess, "Popen", missing)
    feed.start()
    assert feed.snapshot()[0] == "missing"
    assert not os.path.exists(files[0])
    feed.stop()
    assert feed.bars() == []
    feed._sample = ("live", time.monotonic()-2, (.2, .4))
    assert feed.snapshot()[0] == "stalled" and feed.bars() == []


@pytest.mark.parametrize("analyzer,raw,level", [(True, 123, .123), (False, 3, .375)])
def test_feed_reads_complete_frames_and_discards_old_stream(analyzer, raw, level):
    feed = ui_data.SpectrumFeed(4, analyzer=analyzer)

    def samples():
        yield f"-1;0;{raw};1200;\n"
        live = feed.snapshot()
        assert live[0] == "live" and live[2] == (0., 0., level, 1.)
        yield "invalid;0;0;0;\n"
        yield "0;0;\n"
        assert live == feed.snapshot()
        # Replacing the reader must protect the new stream from both late
        # frames and the old reader's end-of-file handler.
        feed._proc = object()
        yield "0;0;0;0;\n"

    feed._proc = SimpleNamespace(stdout=nullcontext(samples()), poll=lambda: 0)
    feed._read(feed._proc)
    assert feed.bars() == [0., 0., level, 1.]
    feed._proc = SimpleNamespace(stdout=nullcontext([]), poll=lambda: 0)
    feed._read(feed._proc)
    assert feed.snapshot()[0] == "unavailable" and not feed.bars()


def test_spectrum_shaders_and_text_fallback():
    pytest.importorskip("PIL")
    model = spectrum.Analyzer()
    for i in range(100):
        frame = model.update(("live", i, tuple(((x+i)%32)/32 for x in range(64))), i/30)
    assert len(frame.history) == spectrum.HISTORY
    for preset in theme.ALL_THEMES:
        p = theme.palette(preset)
        bars = spectrum._raster(512, 54, frame, False, p)
        waterfall = spectrum._raster(512, 54, frame, True, p)
        assert bars.size == waterfall.size == (512, 54)
        assert bars.tobytes() != waterfall.tobytes()
        for w in (14, 34, 70, 160):
            for history in (True, False):
                text = spectrum._text_plot(w, 3, frame, history, p)
                assert [len(line) for line in text.plain.splitlines()] == [w]*3
    assert "1 kHz" in spectrum.scale(60)


def test_dashboard_spectrum_keyboard_click_resize_and_cleanup(monkeypatch):
    _patch_canned_engine(monkeypatch)
    feeds = []

    class Monitor:
        def __init__(self):
            feeds.append(self)
            self.running = False
            self.tick = 0

        def start(self):
            self.running = True

        def stop(self, **kwargs):
            self.running = False

        def snapshot(self):
            self.tick += 1
            return "live", self.tick, (.1, .4, .8, .3) * 16

    async def exercise():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(144, 40)) as pilot:
            await pilot.pause(.15)
            page = app.query_one("#page-dash")
            monkeypatch.setattr(page, "_spectrum_feed", Monitor)
            panel = app.query_one("#viz-scope")
            orb = app.query_one("#orb")
            before = orb.size
            assert not feeds and not panel.display
            await click_hint(pilot, "v")
            await pilot.pause(.15)
            assert panel.display and panel.size.height == 5
            assert orb.size == before and not app.query_one("#tiles").display
            assert panel.frame.bars and feeds[-1].tick > 2
            await pilot.click(panel, offset=(4, 1))
            assert page._history_view and panel.history
            await pilot.press("V")
            assert not panel.history
            await pilot.press("ctrl+g")
            frozen = panel.frame
            await pilot.pause(.16)
            assert panel.paused and panel.frame == frozen
            await pilot.press("ctrl+g", "f10")
            await pilot.pause(.1)
            assert panel.region.x >= app.query_one("#exchange-card").region.right
            assert panel.region.width > 25 and panel.size.height >= 3
            await pilot.resize_terminal(80, 24)
            await pilot.press("f10")
            await pilot.pause(.25)
            small = app.query_one("#compact-spectrum")
            assert small.size.height == 3 and small.frame.bars
            assert not app.query_one("#compact-stats").display
            await pilot.press("f2")
            await pilot.pause(.1)
            assert not feeds[-1].running and page._scope_timer is None
            await pilot.press("f1")
            await pilot.pause(.15)
            assert len(feeds) == 2 and feeds[-1].running
            feeds[-1].snapshot = lambda: ("stalled", 0, ())
            await pilot.pause(.12)
            assert small.frame.state == "stalled" and not small.frame.bars
            await pilot.click(small, offset=(4, 1))
            await pilot.pause(.1)
            assert len(feeds) == 3 and not feeds[-2].running and feeds[-1].running
            assert small.frame.state == "live" and not small.history
            await click_hint(pilot, "v")
            assert not small.display and not feeds[-1].running
            await pilot.press("slash", "v")
            assert not page._viz and app.query_one("#speak-input").value == "v"
            app.query_one("#speak-input").value = "/viz"
            await pilot.press("enter")
            assert page._viz
        assert not any(f.running for f in feeds)
    asyncio.run(exercise())
