"""A durable receipt without a live handle is not proof that its process exited."""
import os
from types import SimpleNamespace

import pytest
from brain import host_sessions as H, task_runtime


@pytest.fixture
def archive(tmp_path, monkeypatch):
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    monkeypatch.setattr(task_runtime, 'state_path', lambda: state / 'ledger.sqlite3')
    monkeypatch.setattr(H, '_signal_live_group', lambda *_: pytest.fail('Archived PID was signalled'))
    with task_runtime.turn('1a2b3c4d5e6f', 'Synthetic archived job', 'moonlight', tmp_path / 'memory.json', owner=True):
        task_runtime.bind(SimpleNamespace(name='local', model='test'))
        turn = task_runtime.current()
        task_runtime.begin('process', {'action': 'status'})
        ident = 'ddee11223344'
        turn.store.start_job(turn, ident)
        def save(status, **extra):
            turn.store.job_update(ident, status, {'environment': 'host', 'pid': os.getpid(), **extra})
        yield turn, ident, save


@pytest.mark.parametrize('status', ['running', 'stopping', 'interrupted', 'error'])
def test_archived_status_without_exit_evidence_is_unknown(archive, status):
    turn, ident, save = archive
    save(status)
    result = H.control('status', ident, wait_ms=0)
    assert result['live_handle'] is False
    assert result['running'] is None
    assert result['process_state'] == 'unknown'
    listed = next(x for x in H.control('list')['jobs'] if x['job_id'] == ident)
    assert listed['running'] is None and listed['process_state'] == 'unknown'
    output = H.control('output', ident)
    assert output['running'] is None and output['live_handle'] is False
    assert 'error' in H.control('stop', ident, wait_ms=0)
    assert 'error' in H.control('input', ident, chars='do not send', wait_ms=0)


@pytest.mark.parametrize('status,code', [('completed', 0), ('error', 7), ('cancelled', -15)])
def test_durable_exit_receipt_can_confirm_stopped(archive, status, code):
    turn, ident, save = archive
    save(status, returncode=code)
    result = H.control('status', ident, wait_ms=0)
    assert result['running'] is False
    assert result['process_state'] == 'exited'
    assert result['returncode'] == code and result['live_handle'] is False


def test_model_context_retains_unknown_interrupted_host_state(archive):
    turn, ident, save = archive
    save('interrupted')
    item = next(x for x in turn.store.job_context(turn.scope) if x['job_id'] == ident)
    assert item['status'] == 'interrupted'
    assert item['running'] is None and item['process_state'] == 'unknown'


@pytest.mark.parametrize('status', ['running', 'stopping', 'interrupted', 'error'])
def test_all_unowned_host_context_states_remain_unknown(archive, status, tmp_path):
    from brain import workspace_jobs
    turn, ident, save = archive
    save(status)
    item = next(x for x in turn.store.job_context(turn.scope) if x['job_id'] == ident)
    assert item['running'] is None and item['process_state'] == 'unknown'
    assert item['live_handle'] is False
    item = next(x for x in workspace_jobs.context(tmp_path / 'memory.json') if x['job_id'] == ident)
    assert item['running'] is None and item['process_state'] == 'unknown'


@pytest.mark.parametrize('action', ['inspect', 'recent'])
def test_task_state_routes_host_receipts_to_host_inspection(archive, tmp_path, action, monkeypatch):
    from brain import workspace_jobs
    turn, ident, save = archive
    save('interrupted')
    monkeypatch.setattr(workspace_jobs, 'control', lambda *_a, **_k: pytest.fail('Host receipt misrouted'))
    result = task_runtime.inspect(tmp_path / 'memory.json', action, ident if action == 'inspect' else '')
    observed = result['job'] if action == 'inspect' else result['jobs'][0]
    assert observed['running'] is None and observed['process_state'] == 'unknown'
    assert observed['live_handle'] is False
    if action == 'inspect':
        assert result['kind'] == 'host_job'


@pytest.mark.parametrize('action', ['status', 'list'])
def test_workspace_compatibility_view_does_not_invent_host_exit(archive, action):
    from brain import workspace_jobs
    turn, ident, save = archive
    save('interrupted')
    result = workspace_jobs.control(action, ident)
    observed = result if action == 'status' else next(x for x in result['jobs'] if x['job_id'] == ident)
    assert observed['running'] is None and observed['process_state'] == 'unknown'
    assert observed['live_handle'] is False


def test_context_uses_only_an_owned_in_process_host_handle(archive, tmp_path, monkeypatch):
    turn, ident, save = archive
    save('running')
    session = H.Session(ident, turn.scope, turn.store, SimpleNamespace(pid=1234, returncode=None),
                        str(tmp_path), tmp_path / 'fixture.log', 0)
    monkeypatch.setattr(H, '_JOBS', {ident: session})
    monkeypatch.setattr(task_runtime, '_process_identity',
                        lambda *_a: pytest.fail('Saved PID was inspected'))
    item = turn.store.job_context(turn.scope)[0]
    assert item['running'] is True and item['live_handle'] is True
    assert item['process_state'] == 'running'
    session.scope = 'different-owner-scope'
    item = turn.store.job_context(turn.scope)[0]
    assert item['running'] is None and item['live_handle'] is False
    session.scope = turn.scope
    session.done.set()
    item = turn.store.job_context(turn.scope)[0]
    assert item['running'] is None and item['live_handle'] is False


def test_failed_supervision_without_reap_stays_unknown_everywhere(archive, tmp_path, monkeypatch):
    import subprocess
    turn, ident, save = archive
    save('running')
    proc = SimpleNamespace(pid=1234, returncode=None, stdin=None, stdout=None)
    log_path = task_runtime.state_path().parent / 'host-processes' / (ident + '.log')
    session = H.Session(ident, turn.scope, turn.store, proc, str(tmp_path), log_path, 0)
    monkeypatch.setattr(H, '_JOBS', {ident: session})
    signals = []
    monkeypatch.setattr(H, '_signal_live_group', lambda *_a: signals.append('owned-cleanup'))
    monkeypatch.setattr(H, '_prune_logs', lambda: None)
    def not_reaped(_session):
        raise subprocess.TimeoutExpired('synthetic reaper', 2)
    monkeypatch.setattr(H, '_reap', not_reaped)
    initial = H._failed_dispatch(turn, ident, proc, str(tmp_path), log_path,
                                 None, session, None, RuntimeError('synthetic supervisor failure'))
    observations = [initial, H.control('status', ident, wait_ms=0),
                    H.control('output', ident), H.context(tmp_path / 'memory.json')[0],
                    H.control('list')['jobs'][0], turn.store.job_context(turn.scope)[0]]
    for observed in observations:
        assert observed['running'] is None
        assert observed['process_state'] == 'unknown' and observed['live_handle'] is False
    assert 'error' in H.control('stop', ident, wait_ms=0)
    assert 'error' in H.control('input', ident, chars='must not send', wait_ms=0)
    assert signals == ['owned-cleanup']
    assert proc.returncode is None and initial['cleanup_complete'] is False


def test_collector_preserves_an_exit_actually_observed_by_reaper(archive, tmp_path, monkeypatch):
    import io
    turn, ident, save = archive
    save('running')
    proc = SimpleNamespace(pid=1234, returncode=None, stdin=None, stdout=None)
    session = H.Session(ident, turn.scope, turn.store, proc, str(tmp_path), tmp_path / 'fixture.log', 0)
    class FailedSelector:
        def register(self, *_args):
            raise RuntimeError('synthetic pipe registration failure')
        def close(self):
            pass
    def reap(value):
        value.reaped = True
        value.proc.returncode = 7
        return 7
    monkeypatch.setattr(H.selectors, 'DefaultSelector', FailedSelector)
    monkeypatch.setattr(H, '_signal_live_group', lambda *_a: False)
    monkeypatch.setattr(H, '_reap', reap)
    monkeypatch.setattr(H, '_mark_completed_log', lambda *_a: None)
    monkeypatch.setattr(H, '_prune_logs', lambda: None)
    H._collect(session, io.BytesIO())
    observed = H._snapshot(session)
    assert observed['returncode'] == 7 and observed['running'] is False
    assert observed['process_state'] == 'exited' and observed['live_handle'] is False
    assert turn.store.job(turn.scope, ident)['returncode'] == 7


@pytest.mark.parametrize('code', [None, False, '0', 0, 7, -15])
def test_lifecycle_requires_integer_exit_evidence(archive, tmp_path, code):
    turn, ident, save = archive
    session = H.Session(ident, turn.scope, turn.store,
                        SimpleNamespace(pid=1234, returncode=code), str(tmp_path), tmp_path / 'fixture.log', 0)
    session.done.set()
    state = H._lifecycle_state(session)
    expected = 'exited' if type(code) is int else 'unknown'
    assert state['process_state'] == expected
    assert state['running'] is (False if type(code) is int else None)
    assert state['live_handle'] is False
