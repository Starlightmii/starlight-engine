"""Voice art runs entirely from the current dashboard's telemetry."""
import asyncio

from types import SimpleNamespace

from engines.voice.tui4 import lightfield, theme
from engines.voice.tui4.app import StarlightApp
from engines.voice.tui4.store import STORE
from engines.voice.tui4.test_snapshots import _patch_canned_engine


def test_voice_frames():
    def render(t, level, state="listening", size=(53, 19)):
        w, h = size
        rows = lightfield.frame(w, h, t, state, level, theme.shell_pal(None), lightfield.Reading())
        assert len(rows) == h
        assert all(len(row.text) == row.cell_length == w for row in rows)
        return [row.text for row in rows]

    ref = render(0, .1)
    assert ref == render(0, .1)
    assert ref != render(0, .95)
    assert ref != render(1, .1)
    assert render(1, 0, "speaking") != render(1, 0, "thinking")
    render(0, 0, "offline", (1, 1))
    render(1, 1, "wake", (160, 55))


def test_voice_view_controls_and_resize(monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "1")
    _patch_canned_engine(monkeypatch)

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(116, 34)) as pilot:
            await pilot.pause(.25)
            orb = app.query_one("#orb")
            await pilot.press("f10")
            for w, h in [(116, 34), (140, 40), (80, 24)]:
                await pilot.resize_terminal(w, h)
                await pilot.pause(.15)
                assert app.has_class("voice-view")
                assert orb.size.width >= w - 4
                assert orb.size.height >= 8
                composer = app.query_one("#speak-input").region
                assert composer.height == 3 and composer.bottom <= h
            for mode in lightfield.MODES:
                assert app.voice_shader == mode
                if mode == "sphere":
                    sphere = app.query_one("#sphere")
                    assert sphere.display and sphere._buf
                else:
                    assert orb.render().plain.strip()
                await pilot.press("ctrl+s")
            assert app.voice_shader == lightfield.MODES[0]
            await pilot.press("ctrl+g")
            assert app.motion_paused
            t = orb._t
            orb._tick()
            assert orb._t == t
            await pilot.press("ctrl+g", "escape")
            assert not app.motion_paused and not app.has_class("voice-view")
            assert app.query_one("#compact-orb").size.width > 0
            await pilot.press("f10", "f2")
            assert not app.has_class("voice-view")
            assert app.query_one("#page-chat").display

    asyncio.run(run())

def test_kitty_graphics_and_fallback(monkeypatch):
    import base64
    import pytest
    pytest.importorskip("PIL")
    for key in ("NO_COLOR", "TMUX", "STY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TERM", "xterm-kitty")
    monkeypatch.setenv("KITTY_WINDOW_ID", "19")
    output = []
    app = SimpleNamespace(is_headless=False, _driver=SimpleNamespace(write=output.append))
    canvas = lightfield.KittyCanvas()
    signal = lightfield.Reading("Listening", "-35 dBFS", levels=(.4, .7))
    rows = lightfield.frame(52, 18, .5, "listening", .42, theme.shell_pal(None),
                            signal, canvas=canvas, app=app)
    assert canvas.sent and all(row.cell_length == 52 for row in rows)
    assert "LISTENING" in rows[8].text
    assert "a=T,U=1,f=100" in output[0]
    chunks = [s.split(";", 1)[1] for s in output[0].split("\033\\") if s]
    assert max(map(len, chunks)) <= 4096
    assert base64.b64decode("".join(chunks)).startswith(b"\x89PNG")
    canvas.release(app)
    assert "a=d,d=I" in output[-1]
    monkeypatch.setenv("TMUX", "mock")
    assert canvas.render(app, 52, 18, [], "#000000") is None


def test_readings_follow_telemetry(monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "1")
    _patch_canned_engine(monkeypatch)

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause(.25)
            dash = app.query_one("#page-dash")
            orb = app.query_one("#orb")
            STORE._set("core_up", True, "test")
            STORE._set("tts_playing", False, "test")

            def send(**updates):
                stats = {"capture": {"rms": .01, "peak": .05, "running": True}, **updates}
                STORE._set("stats", stats, "test")
                dash._poll()
                assert orb.signal == app.query_one("#compact-orb").signal
                return orb.signal.phase

            assert send() == "Listening"
            assert orb.signal.metric == "-40 dBFS"
            before = orb.signal.levels
            dash._poll()
            assert before == orb.signal.levels
            # A new gate reading updates the visible orb before the next stats pass.
            monkeypatch.setattr(STORE, "meter_until", 0.)
            monkeypatch.setattr(STORE, "_meter_retry", 0.)
            def meter(rms, hearing=False, age=0):
                STORE._set("vad_debug", {"capture": {"rms": rms, "running": True},
                           "vad_gate": {"is_speech": hearing, "mic_age_s": age}}, "test")
                dash._meter_tick()

            meter(.1)
            assert orb.signal.mic == orb.signal.metric == "-20 dBFS"
            assert orb.signal.levels[-1] > before[-1]
            assert STORE.get("stats")["capture"]["rms"] == .01
            meter(.05, True)
            assert orb.signal.phase == "Hearing you"
            meter(.05, True, age=3.)
            assert orb.signal.phase == "Mic stopped" and not orb.signal.levels
            STORE._set("vad_debug", {}, "test")
            assert send(live_asr={"active": True, "last_partial": "hello"}) == "Transcribing"
            STORE._set("vad_debug", {"vad_gate": {"is_speech": True}}, "test")
            assert send(live_asr={"active": True, "last_partial": "hello"}) == "Hearing you"
            assert "hello" in app.query_one("#live-exchange").render().plain
            assert send(activity={"active": [{"phase": "tool", "label": "Read notes"}]}) == "Using Tool"
            assert app.query_one("#orb-cap").hint == "Read notes"
            assert "Waiting for the tool result" in app.query_one("#live-exchange").render().plain
            assert send(barge_in={"is_playing": True}) == "Speaking"
            assert send(mic_muted=True) == "Mic paused" and not orb.signal.levels
            assert send(capture={"running": False}) == "Mic stopped"
            assert send(activity={"assistant": {"sleeping": True}}) == "Sleeping"
            monkeypatch.setattr(STORE, "age", lambda key: 15.)
            assert send() == "Signal lost" and orb.state == "offline"
            STORE._set("core_up", False, "test")
            assert send() == "Offline"
    asyncio.run(run())



def test_prism_states_and_audio():
    import pytest
    pytest.importorskip("numpy")
    pytest.importorskip("PIL")
    from . import prism

    def pixels(mode, t=.5, energy=.1):
        img = prism.render(124, "#101218", mode, t, energy)
        assert img.getpixel((0, 0)) == (16, 18, 24)
        return img.tobytes()

    assert len({pixels(mode) for mode in prism._PALETTES}) == len(prism._PALETTES)
    for mode in ("offline", "error", "idle"):
        assert pixels(mode) == pixels(mode, 3., .8)
    assert pixels("hear") != pixels("hear", energy=.9)
    assert pixels("reply") == pixels("reply", energy=.9)
    assert pixels("reply") != pixels("reply", t=1.5)
    assert prism.posture("thinking", lightfield.Reading("Transcribing")) == "read"


def test_prism_terminal_fallback():
    signal = lightfield.Reading("Hearing you", "-24 dBFS", hearing=True)
    for w, h in ((1, 1), (9, 4), (47, 12), (144, 32)):
        lines = lightfield.frame(w, h, .5, "listening", .5, theme.shell_pal(None),
                                 signal, effect="prism")
        assert len(lines) == h and all(line.cell_length == w for line in lines)
        if w > 20:
            assert "HEARING YOU" in lines[-1].text
            assert any("-24 dBFS" in line.text for line in lines)


def test_meter_cadence_and_backoff(monkeypatch):
    from . import store
    cache = store.Store()
    clock = [100.]
    monkeypatch.setattr(store.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(store.ENGINE, "vad_debug", lambda: {"capture": {"rms": .05}})
    cache._set("stats", {"capture": {"running": True}}, "test")
    cache._set("core_up", True, "test")
    cache.poll_voice_meter()
    assert not cache.hits  # no visible orb
    cache.meter_until = 105.
    cache.poll_voice_meter()
    cache.poll_voice_meter()
    cache._poll_vad_debug()
    assert cache.hits == {"vad_debug": 1}
    clock[0] += .125
    cache.poll_voice_meter()
    assert cache.hits == {"vad_debug": 2}
    clock[0] += .125
    cache._set("stats", {"mic_muted": True}, "test")
    cache.poll_voice_meter()
    assert cache.hits == {"vad_debug": 2}

    def fail():
        raise store.EngineOffline("offline")

    monkeypatch.setattr(store.ENGINE, "vad_debug", fail)
    cache._set("stats", {"mic_muted": False}, "test")
    cache.poll_voice_meter()
    clock[0] += .3
    cache.poll_voice_meter()
    assert cache.hits == {"vad_debug": 3}


def test_prism_upload_skips_superseded_frames(monkeypatch):
    for key in ("NO_COLOR", "TMUX", "STY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TERM", "xterm-kitty")
    monkeypatch.setenv("KITTY_WINDOW_ID", "19")
    output = []
    app = SimpleNamespace(is_headless=False, _driver=SimpleNamespace(write=output.append))
    canvas = lightfield.KittyCanvas()
    monkeypatch.setattr(canvas, "_encode", lambda frame, *args: frame.t)

    async def run():
        for tick in (1, 2, 3, 4):
            request = lightfield.PrismFrame("listening", lightfield.Reading(), tick, .5, False)
            assert canvas.render(app, 54, 18, request, "#000000")
        await canvas._job
        assert output == [1, 4]
        for tick in (5, 6, 7):
            request = lightfield.PrismFrame("idle", lightfield.Reading(), tick, 0., False)
            canvas.render(app, 54, 18, request, "#000000")
        await canvas._job
        assert output == [1, 4, 5]
        canvas.release(app)
        assert not canvas.sent and canvas._job is None

    asyncio.run(run())


def test_continuous_clock_and_smooth_input():
    from .kitwidgets import StateOrb

    orb = StateOrb(id="orb", animate=True)
    orb._t = 2400.
    orb._advance(12.)
    before = orb._t
    orb.signal = lightfield.Reading("Hearing you", levels=(.8,), hearing=True)
    orb._advance(12.03)
    assert 0 < orb._t - before <= .031
    assert 0 < orb._envelope < .8
    before = orb._t
    orb._advance(32.)  # e.g. after the window was suspended
    assert 0 < orb._t - before < .09


def test_blend_on_reversal_and_immediate_stop():
    import pytest
    pytest.importorskip("numpy")
    image = pytest.importorskip("PIL.Image")
    mix = lightfield.Transition()

    def draw(state, shade, t):
        frame = lightfield.PrismFrame(state, lightfield.Reading(), t, .2, False)
        bitmap = image.new("RGB", (5, 5), (shade, 0, 0))
        return mix.apply(frame, bitmap, t).getpixel((0, 0))[0]

    assert draw("listening", 10, 1) == draw("thinking", 210, 2) == 10
    midpoint = draw("thinking", 210, 2.14)
    assert 100 <= midpoint <= 120
    assert draw("speaking", 30, 2.16) == midpoint
    assert draw("speaking", 30, 2.50) == 30
    assert draw("idle", 0, 2.51) == 0


def test_orbit_reserves_caption_and_real_meter():
    import pytest
    pytest.importorskip("numpy")
    pytest.importorskip("PIL")
    from .pages.dash import DashPage
    assert DashPage._mic_scale(.01)[1] == "-40 dBFS"
    assert DashPage._mic_scale(0.) == (0., "Silent")
    signal = lightfield.Reading("Hearing you", "-31 dBFS", "-31 dBFS",
                                "Capturing speech", "Moonlight", (.2, .4, 1.), True)
    frame = lightfield.PrismFrame("listening", signal, 1., .5, False)
    for w, h in ((80, 24), (138, 24), (142, 32), (50, 15)):
        cols, rows, side, ratio = lightfield.layout(w, h, (10, 20), True)
        img = lightfield.raster(frame, min(304, side), "#0D1220", ratio)
        assert img.width > img.height and cols <= min(w, len(lightfield._MARKS))
        art = lightfield.frame(w, h, .8, "listening", .3, theme.shell_pal(None),
                               signal, effect="prism")
        assert all(row.cell_length == w for row in art)
        assert "-31 dBFS" in " ".join(row.text for row in art)


def test_dashboard_click_targets(monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "1")
    _patch_canned_engine(monkeypatch)

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause(.2)
            await pilot.click("#orb", offset=(2, 2))
            await pilot.pause(.1)
            assert app.has_class("voice-view")
            await pilot.click("#orb", offset=(2, 2))
            await pilot.pause(.1)
            assert not app.has_class("voice-view")
            await pilot.click("#live-exchange")
            await pilot.pause(.1)
            assert app.query_one("#page-chat").display

    asyncio.run(run())
