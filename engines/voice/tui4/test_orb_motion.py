"""Exercise actual shader, bounded terminal delivery and cached activity updates."""
import asyncio
from datetime import datetime, timezone
import queue
import threading
from types import SimpleNamespace

import pytest

from . import lightfield as art, theme
from .store import Store


def test_continuous_live_morph_and_quick_reversal():
    motion = art.Motion()
    assert motion.sample("work", 100) == motion.sample("tool", 101) == (("work", 1.),)
    middle = motion.sample("tool", 101.12)
    assert dict(middle) == pytest.approx({"tool": .5, "work": .5})
    assert motion.sample("reply", 101.13) == middle
    # A second metadata update must not restart the same transition.
    assert len(motion.sample("reply", 101.19)) == 3
    assert motion.sample("reply", 101.38) == (("reply", 1.),)
    assert motion.sample("work", 101.41, paused=True) == (("work", 1.),)
    for i in range(80):
        parts = motion.sample(("read", "tool", "reply", "listen")[i%4], 102 + i*.031)
        assert len(parts) <= 3 and sum(dict(parts).values()) == pytest.approx(1.)
    assert motion.sample("offline", 107) == (("offline", 1.),)


def test_morph_keeps_moving_and_does_not_use_mic_for_tools():
    pytest.importorskip("numpy")
    pytest.importorskip("PIL")
    p = theme.shell_pal(None)
    tool = art.Reading("Using Tool", task_phase="tool")
    work = art.Reading("Reasoning", task_phase="reasoning")
    assert art.posture("thinking", tool) == "tool"
    assert art.posture("speaking", tool) == "reply"
    assert art.posture("thinking", work) == "work"

    def pixels(signal, t, weights, energy=.5):
        frame = art.PrismFrame("thinking", signal, t, energy, False, art.spectrum(p),
                               p["signature"], weights)
        return art.raster(frame, 128, p["surface"], 1.5).tobytes()

    before = pixels(work, 1., (("work", 1.),))
    assert pixels(tool, 1., (("work", 1.),)) == before
    pair = (("work", .5), ("tool", .5))
    after = pixels(tool, 1., (("tool", 1.),))
    assert after == pixels(tool, 1., (("tool", 1.),), energy=0.)
    assert len({before, pixels(tool, 1., pair), pixels(tool, 1.03, pair), after}) == 4
    for shader in ("prism", "live"):
        def body(signal):
            rows = art.frame(64, 19, 1., "thinking", .3, p, signal, effect=shader)
            return [line.text for line in rows[:6]]
        assert body(tool) != body(work)


def test_busy_writer_coalesces_cold_frame_and_resize(monkeypatch):
    output, rendered = [], []
    buffer = queue.Queue(30)
    driver = SimpleNamespace(_writer_thread=SimpleNamespace(_queue=buffer), write=output.append)
    app = SimpleNamespace(_driver=driver)
    canvas = art.KittyCanvas()
    monkeypatch.setattr(canvas, "available", lambda app: True)
    main_thread = threading.get_ident()

    def encode(frame, *args):
        assert threading.get_ident() != main_thread
        rendered.append(frame.t)
        return (frame.t, args[-1])

    monkeypatch.setattr(canvas, "_encode", encode)

    def submit(t, w=56, state="thinking"):
        frame = art.PrismFrame(state, art.Reading(), t, 0., False)
        assert canvas.render(app, w, 18, frame, "#000000")

    async def run():
        for _ in range(3):
            buffer.put_nowait("other UI")
        submit(1)
        await asyncio.sleep(.045)
        for t in range(2, 25):
            submit(t)
        assert not rendered and not output
        buffer.get_nowait()
        await asyncio.wait_for(canvas._job, 2)
        assert output == [(24, False)]
        submit(25)
        await asyncio.wait_for(canvas._job, 2)
        assert output[-1] == (25, True)
        submit(26, w=32)
        await asyncio.wait_for(canvas._job, 2)
        assert output[-1] == (26, False)
        buffer.put_nowait("busy")
        submit(27, w=32)
        submit(28, w=32, state="idle")
        buffer.get_nowait()
        await asyncio.wait_for(canvas._job, 2)
        assert output[-1] == (28, True) and 27 not in rendered
        canvas.release(app)
        assert not canvas.sent and canvas._job is None

    asyncio.run(run())


def test_meter_phases_cannot_resurrect_old_task_or_relabel_live_model():
    cache = Store()

    def meta(sequence, ident="one"):
        return {"instance_id": ident, "sequence": sequence,
                "generated_at": datetime.now(timezone.utc).isoformat()}

    active = [{"phase": "reasoning", "model": "frozen", "id": "run"}]
    stats = {"capture": {"running": True}, "activity": {"active": active,
             "provider": {"model": "next"}}, "telemetry": meta(20)}
    cache._accept_payload("stats", stats, "/stats")
    stamp = cache.metric("stats").t
    live = {"capture": {"rms": .1}, "playing": False,
            "active": [{**active[0], "phase":"tool"}], "telemetry": meta(21)}
    cache._accept_payload("vad_debug", live, "/debug/wake")
    value = cache.voice_sample()[0].value
    assert value["activity"]["active"] == live["active"]
    assert value["activity"]["provider"]["model"] == "next"
    assert cache.metric("stats").t == stamp and stats["activity"]["active"] == active
    cache._accept_payload("vad_debug", {**live, "active": [], "playing": True,
                                       "telemetry": meta(22)}, "/debug/wake")
    assert not cache._accept_payload("vad_debug", live, "/debug/wake")
    value = cache.voice_sample()[0].value
    assert not value["activity"]["active"] and cache.playing(value)
    cache._accept_payload("stats", {**stats, "telemetry": meta(23)}, "/stats")
    assert cache.voice_sample()[0].value["activity"]["active"] == active
    cache._accept_payload("vad_debug", {**live, "telemetry": meta(25, "two")}, "/debug/wake")
    assert cache.voice_sample()[0].value["activity"]["active"] == active


def test_meter_changes_dashboard_before_slow_poll(monkeypatch):
    from .app import StarlightApp
    from .store import STORE
    from .test_snapshots import _patch_canned_engine
    _patch_canned_engine(monkeypatch)

    async def run():
        async with StarlightApp(no_login=True).run_test(size=(112, 35)) as pilot:
            await pilot.pause(.2)
            app = pilot.app
            dash = app.query_one("#page-dash")
            STORE._set("core_up", True, "test")
            STORE._set("tts_playing", False, "test")
            STORE._set("vad_debug", {}, "test")
            monkeypatch.setattr(STORE, "_meter_retry", 0.)
            monkeypatch.setattr(STORE, "meter_until", 0.)
            STORE._set("stats", {"capture":{"running":True, "rms": .05},
                       "activity":{"active":[]}, "telemetry":{"instance_id":"engine", "sequence":1}}, "test")
            dash._poll()
            for seq, (phase, playing, expected) in enumerate([
                    ("reasoning", False, "work"), ("tool", False, "tool"),
                    ("answering", False, "work"), ("", True, "reply"), ("", False, "listen")], 2):
                STORE._set("vad_debug", {"capture":{"rms":.03}, "playing":playing,
                           "telemetry":{"instance_id":"engine", "sequence":seq},
                           "active":[{"phase":phase, "id":"example"}] if phase else []}, "test")
                dash._meter_tick()
                for name in ("#orb", "#compact-orb"):
                    orb = app.query_one(name)
                    assert art.posture(orb.state, orb.signal) == expected

    asyncio.run(run())


def test_classic_frame_budget_backs_off_and_recovers():
    from .kitwidgets import StateOrb
    orb = StateOrb()
    for _ in range(12):orb._observe_classic_cost(5)
    assert not orb._classic_slow
    orb._observe_classic_cost(40)
    assert orb._classic_slow
    for _ in range(16):orb._observe_classic_cost(5)
    assert not orb._classic_slow


def test_classic_dot_frame_snapshots_reactive_state():
    from .kitwidgets import StateOrb
    orb = StateOrb(state="thinking", level=.5, t0=.4)
    dot = orb._frame_dot()
    args = (.78, .1, .5, .6, 31, False)
    before = dot(*args)
    orb.state = "offline"
    assert dot(*args) == before
    assert orb._frame_dot()(*args) != before
