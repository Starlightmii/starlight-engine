"""Selected TTS observers and mute telemetry use actual runtime authorities."""
import io
import json
from types import SimpleNamespace

import pytest

import tts_endpoints
import voice_loop
from voice_diagnostics import VOICE_DIAGNOSTICS
from test_permissions_http import api


def test_sysmon_uses_selected_tts_playing_endpoint_and_preserves_inflight_speech(api, monkeypatch):
    engine = api.engine
    pipe = engine.PIPELINE
    pipe.post_wake = False
    pipe.barge_in = SimpleNamespace(is_playing=False)
    pipe.cmd_buf = SimpleNamespace(is_recording=False)
    pipe._sysmon_spoke = {}
    pipe.set_tts_playing = lambda *_: pytest.fail("Playing TTS was interrupted")
    monkeypatch.setattr(engine, "_assistant_sleeping", lambda: False)
    def no_audio(*_args, **_kwargs):
        pytest.fail("An announcement started while the selected TTS server was playing")
    for name in ("tts_begin_turn", "tts_speak", "tts_wait_done"):
        monkeypatch.setattr(voice_loop, name, no_audio)
    selected = {"base_url": "http://tts-a.fixture.invalid:9010/"}
    monkeypatch.setattr(tts_endpoints, "get_tts_config", lambda: dict(selected))
    requests = []
    def playing(url, **kwargs):
        requests.append((url, kwargs.get("timeout")))
        return io.BytesIO(json.dumps({"playing": True}).encode())
    monkeypatch.setattr(engine.urllib.request, "urlopen", playing)

    engine.VoicePipeline._sysmon_speak(pipe, "Synthetic alert A", key="synthetic-a")
    selected["base_url"] = "http://tts-b.fixture.invalid:9020"
    engine.VoicePipeline._sysmon_speak(pipe, "Synthetic alert B", key="synthetic-b")

    assert requests == [("http://tts-a.fixture.invalid:9010/playing", 2),
                        ("http://tts-b.fixture.invalid:9020/playing", 2)]
    assert pipe._sysmon_spoke == {}


@pytest.mark.parametrize("muted", [True, False])
def test_voice_diagnostics_reads_actual_mute_lease_view(api, monkeypatch, muted):
    # The old pipeline attribute was never updated by /config or its watchdog.
    api.engine.PIPELINE._mic_muted = not muted
    api.engine.CONFIG["mic_muted"] = muted
    monkeypatch.setattr(VOICE_DIAGNOSTICS, "snapshot", lambda: {})
    status, headers, value = api.request("GET", "/voice/diagnostics")
    assert status == 200
    assert value["input"]["muted"] is muted
    assert headers["Cache-Control"] == "no-store"
