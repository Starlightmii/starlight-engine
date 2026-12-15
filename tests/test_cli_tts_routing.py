"""TTS CLI and agent notification routing with isolated transports only."""
import ast
import io
import json
from pathlib import Path
import subprocess
import sys
import types
import urllib.error
import wave

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cli import tts_commands


def wav_bytes():
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(24000)
        wav.writeframes(b"\0\0" * 24)
    return buffer.getvalue()


@pytest.fixture
def transport(monkeypatch):
    state = {"base": "http://tts-selected.fixture:9991", "calls": [], "responses": [{"status": "ok"}]}
    monkeypatch.setattr(tts_commands, "_configured_base", lambda: state["base"])
    class FakeOpener:
        def open(self, request, timeout):
            state["calls"].append({"url": request.full_url, "body": json.loads(request.data)})
            result = state["responses"].pop(0)
            if isinstance(result, Exception):
                raise result
            return io.BytesIO(result if isinstance(result, bytes) else json.dumps(result).encode())
    monkeypatch.setattr(tts_commands.urllib.request, "build_opener", lambda *args: FakeOpener())
    return state


def http_error(code):
    return urllib.error.HTTPError('http://fixture.invalid', code, 'fixture', {}, io.BytesIO(b''))


def test_speech_endpoint_is_resolved_for_each_invocation(transport, capsys):
    assert tts_commands.say('qiqi', 'fixture one') == 0
    transport['base'] = 'http://tts-updated.fixture:9992'
    transport['responses'] = [{'ok': True}]
    assert tts_commands.say('qiqi', 'fixture two') == 0
    assert [call['url'] for call in transport['calls']] == ['http://tts-selected.fixture:9991/say', 'http://tts-updated.fixture:9992/say']
    assert all(call['body']['file'] is False for call in transport['calls'])
    assert 'accepted the playback request' in capsys.readouterr().out


@pytest.mark.parametrize('error', [urllib.error.URLError('fixture lost response'), TimeoutError(), ValueError('malformed reply')])
def test_lost_or_invalid_speech_outcome_does_not_replay_or_synthesize(transport, error, capsys):
    transport['responses'] = [error]
    assert tts_commands.say('qiqi', 'fixture') == 4
    assert len(transport['calls']) == 1
    assert 'uncertain' in capsys.readouterr().err


@pytest.mark.parametrize('receipt,code', [({'ok': False}, 1), ({'status': 'failed'}, 1), ({}, 3), (b'not json', 4), (http_error(500), 1),
    ({'status': 'ok', 'played': True, 'queued': False}, 3), ({'status': 'ok', 'played': False}, 3),
    ({'status': 'cancelled', 'played': False, 'queued': False}, 3)])
def test_unconfirmed_or_failed_speech_is_not_claimed_as_played(transport, receipt, code, capsys):
    transport['responses'] = [receipt]
    assert tts_commands.say('qiqi', 'fixture') == code
    output = capsys.readouterr()
    assert not output.out
    assert len(transport['calls']) == 1


def test_explicit_queue_acceptance_is_reported_as_acceptance_not_finished_playback(transport, capsys):
    transport['responses'] = [{'status': 'ok', 'played': False, 'queued': True}]
    assert tts_commands.say('qiqi', 'fixture') == 0
    output = capsys.readouterr().out
    assert 'accepted the playback request' in output and 'completed playback' not in output


def test_configured_tts_base_reads_live_registry_each_time(monkeypatch):
    from engines.voice import tts_endpoints
    value = {'base_url': 'http://saved.fixture:9995'}
    monkeypatch.setattr(tts_endpoints, 'get_tts_config', lambda: dict(value))
    assert tts_commands._configured_base() == 'http://saved.fixture:9995'
    value['base_url'] = 'http://changed.fixture:9996'
    assert tts_commands._configured_base() == 'http://changed.fixture:9996'


@pytest.mark.parametrize('unsupported,player_code', [(404, 0), (405, 7)])
def test_definite_unsupported_say_can_synthesize_but_player_exit_is_required(transport, monkeypatch, unsupported, player_code, capsys):
    transport['responses'] = [http_error(unsupported), wav_bytes()]
    paths = []
    def play(argv, **kwargs):
        assert argv[0] == 'paplay'
        path = Path(argv[1]); assert path.is_file() and path.read_bytes() == wav_bytes()
        paths.append(path)
        return subprocess.CompletedProcess(argv, player_code)
    monkeypatch.setattr(tts_commands.subprocess, 'run', play)
    assert tts_commands.say('qiqi', 'fixture') == (0 if player_code == 0 else 1)
    output = capsys.readouterr()
    assert ('completed playback' in output.out) is (player_code == 0)
    assert all(not path.exists() for path in paths)
    assert [call['url'].rsplit('/', 1)[1] for call in transport['calls']] == ['say', 'synthesize']


def test_failed_synthesis_never_starts_player(transport, monkeypatch):
    transport['responses'] = [http_error(404), b'<html>not audio</html>']
    monkeypatch.setattr(tts_commands.subprocess, 'run', lambda *args, **kwargs: pytest.fail('must not play invalid audio'))
    assert tts_commands.say('qiqi', 'fixture') == 1


def test_switchboard_preserves_tts_command_outcome(monkeypatch):
    from cli.switchboard import Switchboard
    calls = []
    monkeypatch.setattr(tts_commands, 'say', lambda voice, text: calls.append((voice, text)) or 4)
    assert Switchboard().tts_say('qiqi', 'fixture') == 4
    assert calls == [('qiqi', 'fixture')]


def test_agent_announcement_uses_current_selected_tts_endpoint(monkeypatch):
    state = {'base': 'http://notify.fixture:9993'}
    monkeypatch.setitem(sys.modules, 'tts_endpoints', types.SimpleNamespace(get_tts_config=lambda: {'base_url': state['base']}))
    requests = []
    tree = ast.parse((ROOT / 'engines/voice/tool_engine.py').read_text())
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == '_agent_announce')
    namespace = {'json': json, 'logger': types.SimpleNamespace(warning=lambda *args: None),
                 'urllib': types.SimpleNamespace(request=types.SimpleNamespace(Request=tts_commands.urllib.request.Request,
                     urlopen=lambda request, **kwargs: requests.append(request) or io.BytesIO(b'{}')))}
    exec(compile(ast.Module(body=[function], type_ignores=[]), 'actual_agent_announcement', 'exec'), namespace)
    namespace['_agent_announce']('fixture completion')
    state['base'] = 'http://notify-updated.fixture:9994'
    namespace['_agent_announce']('fixture later completion')
    assert [request.full_url for request in requests] == ['http://notify.fixture:9993/say', 'http://notify-updated.fixture:9994/say']
    assert all(json.loads(request.data)['play'] is True for request in requests)
