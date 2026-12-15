"""The dashboard uses the original moving, state-specific Braille rings."""
import asyncio
import os
import time
from pathlib import Path

from textual.app import App, ComposeResult

from engines.voice.tui4.app import StarlightApp, TopBar
from engines.voice.tui4.kitwidgets import StateOrb
from engines.voice.tui4.mission_strip import MissionStrip
from engines.voice.tui4.pages.dash import DashPage
from engines.voice.tui4.store import STORE


def test_original_orb_moves_without_a_voice_service():
    class RingOnly(App):
        def compose(self) -> ComposeResult:
            yield StateOrb(state="thinking", level=.7, animate=True)

    async def run():
        async with RingOnly().run_test(size=(38, 16)) as pilot:
            ring = pilot.app.query_one(StateOrb)
            for state in ("thinking", "speaking", "listening", "wake"):
                ring.state = state
                start = ring._t
                prior = ring.render().plain
                await pilot.pause(.30)
                later = ring.render().plain
                assert ring._t > start, state
                assert prior != later, state
                assert any("⠀" < ch <= "⣿" for ch in later), state

    asyncio.run(run())


def test_dashboard_maps_live_state_to_both_original_rings(monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "1")
    monkeypatch.setattr(STORE, "_m", {})
    proof = os.getenv("TUI_RING_PROOF")
    shared = {"voice_loop_enabled":True, "mic_muted":False,
              "capture":{"rms":.03,"peak":.05},
              "ports":{"8771":True, "8780":True, "8081":True, "20128":True, "9880":True},
              "gpu":{"vram_used_gb":2.8, "vram_total_gb":6, "util_pct":27},
              "live_asr":{"finish_latency_ms":126},
              "activity":{"provider":{"model":"fixture-model"},"active":[]}}

    def seed():
        for key in ("core_up", "asr_up", "tts_up", "llm_up"):
            STORE._set(key, True, "fixture")
        STORE._set("health", {"status":"ok"}, "fixture")
        STORE._set("turn_count", 1, "fixture")
        STORE._set("events", {"events":[{"event":"VoiceLoopComplete", "timestamp":time.time(),
            "data":{"transcript":"Check the sample build", "response":"Sample build verified.",
                    "latency":1.28, "stage_ms":{"asr_ms":126,"llm_ttft_ms":315}}}]}, "fixture")

    async def run():
        seed()
        STORE._set("stats", shared, "fixture")
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause(.3)
            dash = app.query_one(DashPage)
            wide = app.query_one("#orb", StateOrb)
            compact = app.query_one("#compact-orb", StateOrb)
            assert type(wide) is StateOrb and type(compact) is StateOrb
            assert app.has_class("compact") and compact.region.height >= 7
            assert app.query_one("#compact-turn").border_title == "Last exchange"
            assert not compact._animate, "frozen visual fixture must not schedule timers"

            def apply(mode, expected):
                STORE._set("stats", {**shared, **mode}, "fixture")
                dash._poll()
                assert wide.state == compact.state == expected
                assert wide.level == compact.level

            apply({}, "listening")
            assert abs(compact.level - .6) < .001
            apply({"activity":{"active":[{"phase":"tool","label":"Verifying sample build"}]}}, "thinking")
            if proof:
                app.query_one(TopBar).render_from(app)
                app.query_one(MissionStrip).render_from(app)
                await pilot.pause(.1)
                Path(proof + "-compact.svg").write_text(app.export_screenshot(title="Starlight / Original ring · thinking fixture"))
            apply({"barge_in":{"is_playing":True}}, "speaking")
            apply({"mic_muted":True}, "idle")
            STORE._set("core_up", False, "fixture")
            dash._poll()
            assert wide.state == compact.state == "offline"
            assert wide.level == compact.level == 0.0

            await pilot.resize_terminal(140,40)
            await pilot.pause(.3)
            app._restore_workspace_layout()
            await pilot.pause(.2)
            assert not app.has_class("compact")
            seed()
            apply({"worker_speaking":"moonlight"}, "speaking")
            assert wide.region.width >= 30 and wide.region.height >= 8
            assert app.query_one("#speak-input").region.height > 0
            if proof:
                app.query_one(TopBar).render_from(app)
                app.query_one(MissionStrip).render_from(app)
                await pilot.pause(.1)
                Path(proof + "-wide.svg").write_text(app.export_screenshot(title="Starlight / Original ring · speaking fixture"))

    asyncio.run(run())
