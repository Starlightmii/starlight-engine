"""Wake-lock tests use synthetic samples and no actual microphone."""
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import time

import numpy as np
import pytest

from brain import frontend, self_control, universal
from backchannel import BackchannelPlayer
from speech_scheduler import SpeechTurn
import control_state
import power_modes
import voice_loop
import wake_lock as W


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("STARLIGHT_KWS_DIR", str(tmp_path / "missing"))
    monkeypatch.setattr(W, "_DEFAULT", None)
    monkeypatch.setattr(power_modes, "_DEFAULT", None)
    monkeypatch.setattr(self_control, "_MODE_CACHE", None)
    return W.controller()


def missing(*args):
    raise ImportError("mock")


class Detector:
    def __init__(self, phrases):
        self.phrases = phrases
        self.seen = []

    def feed(self, chunk):
        self.seen.append(chunk)
        return chunk


def test_kws_dynamic_file_tuning_and_cpu(monkeypatch, tmp_path):
    seen = {}
    for part in ("encoder", "decoder", "joiner"):
        (tmp_path / f"{part}-epoch-12-avg-2-chunk-16-left-64.onnx").write_bytes(b"fixture")
    (tmp_path / "tokens.txt").write_text("▁NORTH 11\n▁STAR 12\n")
    class Processor:
        def __init__(self, model_file):
            assert model_file.endswith("bpe.model")

        def encode(self, text, out_type):
            assert out_type is str and text == "NORTH STAR"
            return ["▁NORTH", "▁STAR"]
    class MockKWS:
        def __init__(self, **kw):
            seen.update(kw)
            p = Path(kw["keywords_file"])
            assert p.stat().st_mode & 0o777 == 0o600
            seen["line"] = p.read_text()

        def create_stream(self):
            return SimpleNamespace(accept_waveform=lambda rate, audio: seen.update(rate=rate, audio=audio))

        def is_ready(self, stream):
            return True

        def decode_stream(self, stream):
            pass

        def get_result(self, stream):
            return "key0"

        def reset_stream(self, stream):
            seen["reset"] = True

    monkeypatch.setitem(sys.modules, "sentencepiece", SimpleNamespace(SentencePieceProcessor=Processor))
    monkeypatch.setitem(sys.modules, "sherpa_onnx", SimpleNamespace(KeywordSpotter=MockKWS))
    k = W.CpuSpotter(["North-star!"], directory=tmp_path, standalone=False)
    assert not Path(seen["keywords_file"]).exists()
    assert seen["line"] == "▁NORTH ▁STAR :1.5 #0.35 @key0\n"
    assert seen["num_threads"] == 2 and seen["provider"] == "cpu"
    assert k.feed(np.array([-32768, 0, 16384], dtype=np.int16)) == "North-star!"
    assert seen["rate"] == 16000 and seen["reset"]
    assert seen["audio"].tolist() == [-1., 0., .5]


def test_no_unsupported_or_injected_tokens():
    encoder = SimpleNamespace(encode=lambda *args, **kwargs: ["<unk>"])
    with pytest.raises(ValueError):
        W.keyword_lines(["moon"], encoder, {"<unk>"})
    with pytest.raises(ValueError):
        W.validate_phrase("hey\nanother keyword")
    with pytest.raises(ValueError):
        W.validate_phrase("  ...  ")
    with pytest.raises(ValueError):
        W.keyword_lines(["wake"], encoder, set(), threshold=1.2)


def test_strict_lock_persists_without_public_phrase(isolated):
    gate = isolated
    gate.factory = missing
    seen = []
    gate.on_silence = lambda: seen.append("quiet")
    gate.on_ready = lambda text, confirm: seen.append((text, confirm))
    result = gate.lock("North Star")
    assert result["locked"] and result["listener"] == "asr_fallback"
    assert "North Star" not in json.dumps(result)
    assert seen == ["quiet"] and gate.path.stat().st_mode & 0o777 == 0o600
    data = json.loads(gate.path.read_text())
    assert data["previous_mode"] == "boost" and data["locked_at"]
    assert W.WakeLock(gate.path, factory=missing).locked
    assert not gate.lock("replacement")["ok"]
    for text in ("star", "north", "say north star", "north star later", "wake up", ""):
        assert gate.transcript(text) is None and gate.locked
    assert gate.transcript("NORTH,   star!")["changed"]
    assert seen[-1] == ("Online. Ready when you are.", True)
    assert not gate.unlock()["changed"] and len(seen) == 2
    assert not gate.locked and "North Star" not in gate.path.read_text()
    assert not W.WakeLock(gate.path).locked


def test_kws_exact_lock_and_debounce(isolated, monkeypatch):
    now = [10.]
    gate = isolated
    gate.clock = lambda: now[0]
    gate.factory = Detector
    confirmed = []
    gate.on_ready = lambda *args: confirmed.append(args)
    gate.lock("blue lights")
    assert gate.bypass_asr and gate.status()["listener"] == "cpu_kws"
    assert gate.transcript("blue lights") is None
    assert gate.feed("blue") and gate.locked
    assert gate.feed("starlight wake up") and gate.locked
    assert gate.feed("blue lights")
    for _ in range(100):
        if not gate._triggering:
            break
        time.sleep(.005)
    assert not gate.locked and len(confirmed) == 1
    gate.lock("blue lights")
    now[0] = 12.999
    gate.feed("blue lights")
    assert gate.locked
    now[0] = 13.
    gate.feed("blue lights")
    for _ in range(100):
        if not gate._triggering:
            break
        time.sleep(.005)
    assert not gate.locked and len(confirmed) == 2


def test_locked_suppresses_everything_except_unlock(isolated, monkeypatch):
    gate = isolated
    gate.factory = missing
    epoch = self_control.epoch()
    gate.lock("blue horizon")
    assert self_control.sleeping() and self_control.interrupted(epoch)
    monkeypatch.setattr(voice_loop.urllib.request, "urlopen", lambda *a, **k: pytest.fail("TTS I/O"))
    assert voice_loop.tts_speak("Hello", "zero_two")["status"] == "skipped"
    assert voice_loop.tts_speak_direct("Hey", "zero_two")["played"] is False
    assert voice_loop.tts_begin_turn() is None
    assert voice_loop.request_voice_preload("zero_two") == "disabled"
    bc = BackchannelPlayer.__new__(BackchannelPlayer)
    bc.enabled = True
    assert not bc.maybe_play("zero_two", 1.5) and not bc.play_presence_ack("zero_two")
    turn = SpeechTurn(lambda *a: pytest.fail("speech sent"), lambda:False)
    assert not turn.submit("Still working", progress=True)
    assert not turn.submit("Hello")
    assert universal.execute("calculator", {"expression":"2+2"}, None, "moonlight")["status"] == "locked"
    assert not list(universal.generate("do anything", "moonlight", [], None))
    assert not list(frontend.stream_reply("open browser", "moonlight", [], None))
    assert self_control.dispatch("wake up", "moonlight", "starlight").ignored
    assert self_control.dispatch("blue horizon", "moonlight", "other").ignored
    assert self_control.dispatch("blue horizon", "moonlight", "starlight", text_input=True).ignored
    assert self_control.dispatch("blue horizon", "moonlight", "starlight").kind == "unlock"
    assert not gate.locked and self_control.interrupted(epoch)


def test_asr_transcript_gate_never_leaks_locked_conversation(isolated, monkeypatch):
    gate = isolated
    gate.factory = missing
    loop = voice_loop.VoiceLoop()
    monkeypatch.setattr(voice_loop, "is_self_echo", lambda text: False)
    monkeypatch.setattr(voice_loop, "_log_turn", lambda *a,**k: pytest.fail("archived"))
    monkeypatch.setattr(voice_loop, "tts_speak_direct", lambda *a,**k: pytest.fail("spoke"))
    def send(text):
        return loop.process_command(np.zeros(3200,dtype=np.int16), "zero_two", pre_transcript=text,
                                    speaker="starlight", speak=True)
    result = send("don't move or say anything until I say lunar return")
    assert result["intent"] == "self_wake_lock" and result["transcript"] == ""
    assert gate.locked
    for text in ("say lunar return", "hello", "open browser", "unmute yourself"):
        result = send(text)
        assert result["sleep_ignored"] and result["response"] == result["transcript"] == ""
    result = send("Lunar, return.")
    assert result["intent"] == "self_unlock" and result["transcript"] == ""
    assert not gate.locked


def test_offline_recovery_and_mode_restore(isolated, monkeypatch):
    gate = isolated
    gate.factory = missing
    gate.power.desired = power_modes.MODES["power_save"].copy()
    assert gate.lock("unusual phrase")["listener"] == "unavailable"
    assert "sherpa-onnx" in gate.status()["notice"]
    assert gate.feed("unusual phrase") and gate.locked
    gate.power.desired = power_modes.MODES["boost"].copy()
    called = []
    monkeypatch.setattr(gate.power, "restore", lambda flags: (called.append(flags) or {"ok":True}))
    assert gate.unlock()["changed"] and called == [power_modes.MODES["power_save"]]


def test_owner_can_recover_corrupt_lock_without_asr(isolated):
    p = isolated.path
    p.parent.mkdir(exist_ok=True)
    p.write_text('{"locked":"false"}')
    gate = W.WakeLock(p)
    assert gate.locked and gate.bypass_asr
    assert gate.unlock(restore=False)["changed"] and not gate.locked
    assert control_state.load(p)["locked"] is False


def test_balanced_wake_calls_boost_only_once(isolated, monkeypatch):
    gate = isolated
    gate.power.desired = power_modes.MODES["balanced"].copy()
    gate.factory = Detector
    gate.configure()
    calls = []
    monkeypatch.setattr(gate.power,"set_mode",lambda mode:(calls.append(mode) or {"ok":True}))
    assert gate.feed("other") and not calls
    for _ in range(10):
        gate.feed("starlight wake up")
    for _ in range(100):
        if not gate._triggering:
            break
        time.sleep(.005)
    assert calls == ["boost"]


def test_alarm_still_recorded_without_announcement_or_cue(isolated, monkeypatch, tmp_path):
    from desktop import alarms, os_control
    monkeypatch.setenv("STARLIGHT_ALARMS_DB", str(tmp_path / "alarm-fixture.db"))
    monkeypatch.setattr(alarms, "_CALLBACK", lambda text: pytest.fail("spoken alarm"))
    monkeypatch.setattr(os_control, "play_sound", lambda cue: pytest.fail("alarm sound"))
    assert alarms.set_alarm(seconds=3, now=1000)["status"] == "completed"
    isolated.factory = missing
    isolated.lock("midnight sky")
    assert alarms.tick(now=1004)["fired"]
    assert not alarms.dispatch({"action": "set", "seconds":60})["verified"]
    assert not os_control.dispatch({"action":"volume"})["verified"]
    isolated.unlock()
    assert not alarms.tick(now=1010)["fired"]


def test_named_sound_assets_and_lock(tmp_path, isolated, monkeypatch):
    import wave
    from desktop import os_control
    monkeypatch.setattr(os_control, "SFX_DIR", tmp_path)
    cues = []
    for name in ("wake", "sleep", "cat_meow", "cat_purr"):
        path = os_control.ensure_cue(name)
        assert path.name == name + ".wav"
        with wave.open(str(path), "rb") as f:
            cues.append(f.readframes(f.getnframes()))
    assert len(set(cues)) == 4
    isolated.factory = missing
    isolated.lock("stars")
    monkeypatch.setattr(os_control.subprocess, "Popen", lambda *a,**k: pytest.fail("played during lock"))
    assert not os_control.play_sound("wake")["verified"]


@pytest.mark.parametrize("leading,trailing", [(True,False),(False,True),(False,False)])
def test_isolated_phrase_boundary(leading,trailing):
    check = W.PhraseBoundary()
    frame = np.zeros(3*16000,dtype=np.float32)
    frame[15000:30300] = .1
    if leading:
        frame[5100:11500] = .1
    if trailing:
        frame[34100:46000] = .1
    check.accept(frame[:32000])
    check.candidate("unlock", [1.12, 1.4, 1.7])
    assert check.finish() is None
    check.accept(frame[32000:])
    assert check.finish() == (None if leading or trailing else "unlock")
    assert check.finish() is None


@pytest.mark.parametrize("healthy", [False, True])
def test_transcript_fallback_depends_on_running_asr(isolated, healthy):
    gate = isolated
    gate.factory = missing
    gate.asr_ready = lambda: healthy
    result = gate.lock("Crystal portal")
    assert result["listener"] == ("asr_fallback" if healthy else "unavailable")
    assert gate.bypass_asr is (not healthy)
    if not healthy:
        assert "sherpa-onnx" in result["message"] and "/power/unlock" in result["message"]
        assert not gate.transcript("crystal portal")
        assert gate.locked
    gate.on_ready = lambda *args: pytest.fail("silent unlock made a sound")
    import voice_controls
    assert voice_controls.http("/power/unlock", {"audible": False})["changed"]
    assert not gate.locked


def test_missing_or_mismatched_restore_data_does_not_open_gate(isolated):
    gate = isolated
    control_state.save(gate.path, dict(locked=True, locked_at="now", unlock_phrase="return"))
    recovered = W.WakeLock(gate.path, factory=missing)
    assert recovered.status()["locked"] and recovered.bypass_asr
    assert "Unreadable" in recovered.status()["notice"]
    assert recovered.unlock()["changed"]


def test_transitions_do_not_send_audio_to_a_starting_engine(isolated):
    isolated.power.transitioning = True
    assert isolated.feed("unrelated") is True
    isolated.power.transitioning = False
    assert isolated.feed("voice") is False


def test_direct_phase1_actions_respect_persisted_lock(isolated):
    from desktop import os_control, alarms, system_care
    isolated.factory = missing
    isolated.lock("Blue flame")
    for service, action in [(os_control, "volume"), (alarms, "list"), (system_care, "scan")]:
        result = service.dispatch({"action": action})
        assert not result.get("ok") and "lock" in str(result).lower()


def test_audio_telemetry_redacts_lock_turn_and_fallback(isolated):
    import voice_controls
    raw = {"last_partial":"stay quiet until I say earth rise", "last_final":"Earth rise",
           "last_committed":"Earth", "last_provisional":"rise","active": True}
    semantic, live = voice_controls.public_audio_stats({"transcript":"earth"}, raw)
    assert live["active"] and not semantic["transcript"]
    assert "earth" not in json.dumps(live).lower()
    assert raw["last_final"] == "Earth rise"
    isolated.factory = missing
    isolated.lock("different phrase")
    semantic, live = voice_controls.public_audio_stats({"transcript":"private"}, {"last_final":"private"})
    assert (semantic["transcript"], live["last_final"]) == ("", "")


def test_quiet_keyword_input_stays_bounded_and_off_the_main_mic(monkeypatch):
    from collections import deque
    from types import SimpleNamespace
    k = W.CpuSpotter.__new__(W.CpuSpotter)
    k.boundary = W.PhraseBoundary()
    k._idle, k._gain, k._silence = True, 1., 0
    k._preroll, k._onset, k._onset_samples = deque(maxlen=7), [], 0
    k._levels = deque(maxlen=40)
    k.kws = SimpleNamespace(create_stream=lambda: SimpleNamespace(accept_waveform=lambda *args: None))
    seen = []
    monkeypatch.setattr(k, "_consume", lambda wave: seen.append(wave))
    silence = np.zeros(1280, dtype=np.int16)
    for _ in range(35):
        assert k.feed(silence) is None
    assert len(k._preroll) == 7 and not seen
    quiet = np.full(1280, 76, dtype=np.int16)
    for _ in range(4):
        k.feed(quiet)
    assert k._gain == 7. and seen[0].max() > .01
    assert (quiet == 76).all()
    loud = np.full(1280, -30000, dtype=np.int16)
    k.feed(loud)
    assert seen[-1].min() == -1. and (loud == -30000).all()
    for _ in range(13):
        k.feed(silence)
    assert k._idle
    for _ in range(4):
        k.feed(loud)
    assert k._gain == 1.
    # Steady room noise is above the cold-start threshold. It must settle
    # even when the first few chunks have been amplified.
    noise = np.full(1280, 46, dtype=np.int16)
    for _ in range(80):
        k.feed(noise)
    count = len(seen)
    for _ in range(80):
        k.feed(noise)
    assert k._idle and len(seen) == count
    assert len(k._levels) == 40 and len(k._preroll) == 7


def test_lock_covers_legacy_shortcut_paths(isolated, monkeypatch):
    from intent_router import route_intent
    isolated.factory = missing
    isolated.lock("east star")
    monkeypatch.setattr("intent_router._run", lambda *a, **k: pytest.fail("ran a shortcut"), raising=False)
    assert frontend.quick_action("pause", "moonlight", "starlight") is None
    assert route_intent("pause", "moonlight") is None


def test_shifted_kws_results_share_one_audio_clock():
    """Two native detections at different offsets produce a single match."""
    class Stream:
        ready = False

        def accept_waveform(self, rate, audio):
            assert rate == 16000
            self.ready = True

    class Recognizer:
        def is_ready(self, stream):
            return stream.ready

        def decode_streams(self, streams):
            for stream in streams:
                stream.ready = False

        def get_result(self, stream):
            stamp = stream.delay
            return SimpleNamespace(keyword="key0", timestamps=[.6 + stamp, .9 + stamp])

    k = W.CpuSpotter.__new__(W.CpuSpotter)
    k.phrases = ("north star",)
    k.boundary = W.PhraseBoundary()
    k.kws = Recognizer()
    k.kws.keyword_spotter = k.kws
    k._streams = [(Stream(), offset) for offset in (0., .095, .24)]
    for stream, delay in k._streams:
        stream.delay = delay
    audio = np.zeros(16_000, dtype=np.float32)
    audio[9000:15000] = .08
    assert k._consume(audio) is None
    assert k.boundary.pending[1] == pytest.approx(.9)
    assert k._consume(np.zeros(12000, dtype=np.float32)) == "north star"
    assert k.boundary.finish() is None


@pytest.mark.parametrize("timestamps", [[.6, .9], [2., 1.], [3., 5.], [float("nan"), 3.]])
def test_stale_or_bad_kws_times_cannot_unlock(timestamps):
    boundary = W.PhraseBoundary()
    boundary.accept(np.zeros(16_000 * 4, dtype=np.float32))
    boundary.candidate("anything", timestamps)
    assert boundary.pending is None and boundary.finish() is None
