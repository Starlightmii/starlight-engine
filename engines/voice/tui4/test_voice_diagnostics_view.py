"""Audio-only dashboard, Mic Lab, and Doctor diagnostics contracts."""
import asyncio
import time

from engines.voice.tui4.app import StarlightApp
from engines.voice.tui4.store import STORE
from engines.voice.tui4.voice_diagnostics import alerts, cached_payload, diagnostic_lines


def sample():
    now = time.time()
    return {
        "latest": {"ts": now - 5, "outcome": "ok", "capture_end_reason": "vad_silence",
                   "stage_ms": {"asr_ms": 430, "first_reply_ms": 612, "first_audio_out_ms": 950,
                                "end_to_end_ms": 1800, "endpoint_ms": 403}},
        "input": {"rms": .0243, "peak": .156, "capture_active": False},
        "vad": {"enabled": True, "threshold": .42, "silence_ms": 430, "mean_frame_ms": 3.04},
        "asr": {"backend": "parakeet", "streaming": True},
        "alerts": [{"level": "warn", "key": "slow_asr", "message": "ASR slow · 430 ms", "ts": now-1},
                   {"level": "error", "key": "asr_failed", "message": "ASR failed on previous turn", "ts": now-6}],
    }


def test_audio_only_rows_keep_missing_values_and_measurement_labels():
    rows = diagnostic_lines(sample())
    assert "capture —" in rows[1] and "endpoint wait 403 ms" in rows[1]
    assert "ASR finalize 430 ms" in rows[1] and "audio queued 950 ms" in rows[2]
    assert "parakeet (streaming)" in rows[3]
    assert "threshold 0.42" in rows[4]
    assert "RMS 0.0243 · peak 0.1560" in rows[5]
    assert "unavailable" in diagnostic_lines(None)[0]
    assert "No audio turn measured" in diagnostic_lines({})[0]
    STORE._set("perf", {"turns": [{"stage_ms": {"asr_ms": 123}}]}, "typed fixture")
    assert cached_payload() is None
    STORE._set("voice_diagnostics", sample(), "fixture")
    assert cached_payload() is not None
    STORE._set("core_up", False, "fixture")
    assert cached_payload() is None


def test_alerts_deduplicate_keep_timestamps_and_strip_control_characters():
    p = sample()
    p["alerts"].extend([dict(p["alerts"][0]), {"level": "warn", "message": "bad", "ts": float("inf")}])
    p["alerts"][0]["message"] += "\x00"
    a = alerts(p)
    assert [x.level for x in a] == ["warn", "error"]
    assert a[0].message == "ASR slow · 430 ms"
    assert a[0].ts == p["alerts"][0]["ts"]


def test_dashboard_drawer_miclab_and_doctor_across_layouts(monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "1")

    async def run():
        STORE._set("core_up", True, "test")
        STORE._set("voice_diagnostics", sample(), "fixture")
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause(.30)
            dash = app.query_one("#voice-notification-panel")
            assert dash.display and dash.region.height == 1
            assert "ASR slow" in dash.render().plain
            await pilot.press("n")
            await pilot.pause(.12)
            from engines.voice.tui4.drawer import NotifList
            drawer = app.screen.query_one(NotifList)
            assert "ASR failed on previous turn" in drawer.render().plain
            await pilot.press("escape")
            await pilot.press("f4")
            await pilot.pause(.20)
            miclab = app.query_one("#mic-voice-diagnostics")
            assert miclab.display and "ASR finalize 430 ms" in miclab.render().plain
            assert len(miclab.render().plain.splitlines()) == miclab.size.height == 3
            assert miclab.render().plain.startswith("Mic idle")
            await pilot.resize_terminal(140, 40)
            for payload, height in (({}, 4), (sample(), 6)):
                STORE._set("voice_diagnostics", payload, "fixture")
                miclab.refresh_reading()
                await pilot.pause(.1)
                assert miclab.region.height == height
            await pilot.press("f6")
            await pilot.pause(.20)
            doctor = app.query_one("#doctor-voice-diagnostics")
            assert doctor.display and "endpoint wait 403 ms" in doctor.render().plain
            await pilot.press("f1")
            await pilot.pause(.12)
            assert app.query_one("#voice-notification-panel").display

    asyncio.run(run())
