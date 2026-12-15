"""Turn routing and lost-response cases, without microphone or TTS services."""
import io
import json
from threading import RLock
from types import SimpleNamespace

import pytest
import voice_loop as V
from brain import self_control
from test_permissions_http import api

A = 'http://tts-a.fixture.invalid:9010'
B = 'http://tts-b.fixture.invalid:9020'


@pytest.fixture
def routing(monkeypatch):
    state = SimpleNamespace(endpoint=A, calls=[])
    monkeypatch.setattr(V, 'tts_base', lambda: state.endpoint)
    monkeypatch.setattr(V, 'tts_mode_off', lambda: False)
    monkeypatch.setattr(V, 'tts_register_spoken', lambda *_: None)
    monkeypatch.setattr(V, 'TTS_ENGINE', 'gsv_lite')
    monkeypatch.setattr(self_control, 'sleeping', lambda: False)
    monkeypatch.setattr(V, '_trace_mark', lambda *_a, **_kw: None)
    return state


def response(value):
    return io.BytesIO(json.dumps(value).encode())


def test_playback_polling_freezes_endpoint_before_selection_changes(routing, monkeypatch):
    def request(req, **kwargs):
        routing.calls.append(req.full_url)
        routing.endpoint = B
        return response({'playing': len(routing.calls) == 1, 'remaining_s': 0.01})
    monkeypatch.setattr(V.urllib.request, 'urlopen', request)
    assert V.tts_wait_done(timeout=1)
    assert routing.calls == [A + '/playing', A + '/playing']


def test_prepare_capability_and_submission_use_same_endpoint(routing, monkeypatch):
    monkeypatch.setenv('STARLIGHT_EXPERIMENTAL_SPEECH_PREPARE', '1')
    monkeypatch.setattr(V._gpu_admission, 'GOVERNOR', SimpleNamespace(allow_prepare=lambda *_: True))
    def request(req, **kwargs):
        url = req if isinstance(req, str) else req.full_url
        routing.calls.append(url)
        routing.endpoint = B
        return response({'prepared_speech': True} if url.endswith('/config') else {'prepared': True, 'status': 'prepared'})
    monkeypatch.setattr(V.urllib.request, 'urlopen', request)
    assert V.tts_prepare_candidate('Synthetic sentence.', 'qiqi', 7, cancelled=lambda: False)['prepared']
    assert routing.calls == [A + '/config', A + '/say']


def test_deferred_preload_keeps_originating_turn_endpoint(routing, monkeypatch):
    deferred = []
    def queue(voice, turn_id, send, cancelled):
        deferred.append((send, voice, turn_id))
        return 'queued'
    monkeypatch.setattr(V._gpu_admission, 'GOVERNOR', SimpleNamespace(request=queue))
    monkeypatch.setattr(V.urllib.request, 'urlopen', lambda req, **kw: (routing.calls.append(req.full_url) or response({'ok': True})))
    assert V.request_voice_preload('qiqi', 7) == 'queued'
    routing.endpoint = B
    send, voice, turn_id = deferred.pop()
    send(voice, turn_id)
    assert routing.calls == [A + '/preload']


@pytest.mark.parametrize('operation,path', [
    (lambda: V.tts_begin_turn(endpoint=A), '/begin_turn'),
    (lambda: V.tts_turn_aborted(7, endpoint=A), '/turn'),
    (lambda: V.tts_cancel_playback(7, endpoint=A), '/playback/cancel'),
    (lambda: V.tts_wait_done(timeout=1, endpoint=A), '/playing'),
    (lambda: V.tts_stop(endpoint=A), '/stop'),
    (lambda: V.tts_speak('Synthetic sentence.', 'qiqi', 7, 0, cancelled=lambda: False, endpoint=A), '/say'),
])
def test_explicit_turn_endpoint_overrides_new_saved_selection(routing, monkeypatch, operation, path):
    routing.endpoint = B
    def request(req, **kwargs):
        routing.calls.append(req.full_url)
        return response({'turn_id': 7, 'playing': False, 'queued': True, 'status': 'ok'})
    monkeypatch.setattr(V.urllib.request, 'urlopen', request)
    operation()
    assert routing.calls == [A + path]


@pytest.mark.parametrize('failure', ['timeout', 'invalid-json', 'server-error'])
def test_unmanaged_sentence_never_replays_uncertain_post(routing, monkeypatch, failure):
    def request(req, **kwargs):
        routing.calls.append(req.full_url)
        routing.endpoint = B
        if failure == 'timeout': raise TimeoutError('synthetic lost response')
        if failure == 'server-error': raise V.urllib.error.HTTPError(req.full_url, 503, 'synthetic', None, None)
        return io.BytesIO(b'not-json')
    monkeypatch.setattr(V.urllib.request, 'urlopen', request)
    monkeypatch.setattr(V, '_tts_resume', lambda **kw: pytest.fail('Unexpected resume'))
    monkeypatch.setattr(V, '_tts_recover', lambda *_a, **_kw: pytest.fail('Unexpected restart'))
    result = V.tts_speak('Synthetic sentence.', 'qiqi', 7)
    assert result['outcome'] == 'unconfirmed'
    assert routing.calls == [A + '/say']


def test_unmanaged_declined_playback_is_not_resubmitted(routing, monkeypatch):
    def request(req, **kwargs):
        routing.calls.append(req.full_url)
        return response({'played': False, 'queued': False})
    monkeypatch.setattr(V.urllib.request, 'urlopen', request)
    monkeypatch.setattr(V, '_tts_resume', lambda **kw: pytest.fail('Unexpected resume'))
    assert V.tts_speak('Synthetic sentence.', 'qiqi', 7)['played'] is False
    assert routing.calls == [A + '/say']


def test_lease_and_legacy_playback_retain_server_until_release(api, monkeypatch):
    engine = api.engine
    monkeypatch.setattr(engine, '_tts_playing_watchdog', lambda: None)
    selected = [A]
    monkeypatch.setattr(engine, '_selected_tts_base', lambda: selected[0])
    pipe = engine.VoicePipeline.__new__(engine.VoicePipeline)
    pipe._tts_state_lock = RLock()
    pipe._tts_lease = None
    pipe._tts_playing_since = 0
    pipe.cmd_buf = SimpleNamespace(is_recording=False)
    pipe.barge_in = engine.BargeInController()
    lease = pipe.claim_tts_playback(7)
    selected[0] = B
    assert lease.endpoint == A and pipe.tts_playback_endpoint() == A
    assert pipe.release_tts_playback(lease)
    assert pipe.tts_playback_endpoint() == B
    pipe.set_tts_playing(True, endpoint=A)
    assert pipe.tts_playback_endpoint() == A
    pipe.set_tts_playing(False)
    assert pipe.tts_playback_endpoint() == B


def test_failed_new_asr_start_never_authorizes_old_final_or_audio(api, monkeypatch):
    import live_asr
    engine = api.engine
    pipe = engine.VoicePipeline.__new__(engine.VoicePipeline)
    pipe._tts_state_lock = RLock()
    pipe._asr_switch_lock = RLock()
    pipe._capture_generation = 7
    pipe._on_asr_partial = lambda *_: None
    sent = []
    old = SimpleNamespace(send_chunk=sent.append, final='previous transcript')
    pipe.live_asr = old
    pipe._live_asr_capture = (6, old)
    monkeypatch.setattr(live_asr, 'next_start', lambda *_a, **_kw: (old, False))
    assert pipe._start_live_asr() is False
    assert pipe._live_asr_for_capture() is None
    pipe._send_live_asr_chunk(object())
    assert sent == [] and old.final == 'previous transcript'


def test_successful_asr_capture_is_retired_at_next_generation(api, monkeypatch):
    import live_asr
    engine = api.engine
    pipe = engine.VoicePipeline.__new__(engine.VoicePipeline)
    pipe._tts_state_lock = RLock()
    pipe._asr_switch_lock = RLock()
    pipe._capture_generation = 7
    pipe._on_asr_partial = lambda *_: None
    sent = []
    stream = SimpleNamespace(send_chunk=sent.append)
    pipe.live_asr = stream
    monkeypatch.setattr(live_asr, 'next_start', lambda *_a, **_kw: (stream, True))
    assert pipe._start_live_asr(['pre-roll'])
    assert pipe._live_asr_for_capture() is stream
    pipe._send_live_asr_chunk('current')
    pipe._capture_generation += 1
    assert pipe._live_asr_for_capture() is None
    pipe._send_live_asr_chunk('next')
    assert sent == ['pre-roll', 'current']
