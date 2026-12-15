"""TTS is_playing latch regression tests (2026-10-18).

`barge_in.is_playing` guards EVERY wake trigger and turn open
(`if not self.barge_in.is_playing`). Two ways it stuck True forever, each
deafening the voice loop with nothing in the log:

  1. `_play_fallback_ack` and `_sysmon_speak` called
     set_tts_playing(True) ... set_tts_playing(False) without try/finally.
     A raising tts_speak/tts_wait_done skipped the clear.
  2. Any external `{"playing": true}` push whose matching false never came.

Fixes under test:
  - direct reply helpers release only their own lease (behavioral cases live
    in test_direct_speech_ownership.py);
  - set_tts_playing stamps `_tts_playing_since` when the latch rises;
  - `_tts_playing_watchdog` consults the TTS server's GET /playing and
    clears a stale latch only when the server reports idle.
"""
import ast
import os
import unittest
import pytest

MAIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "main.py")


def _load():
    with open(MAIN, encoding="utf-8") as fh:
        src = fh.read()
    return src, ast.parse(src)


def _find_fn(tree, name):
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef) and fn.name == name:
            return fn
    return None


class TestSpeakHelpersClearLatch(unittest.TestCase):
    def setUp(self):
        self.src, self.tree = _load()

    def test_set_tts_playing_stamps_timestamp(self):
        fn = _find_fn(self.tree, "set_tts_playing")
        self.assertIsNotNone(fn)
        stamped = False
        for n in ast.walk(fn):
            if not isinstance(n, ast.Assign):
                continue
            for t in n.targets:
                if isinstance(t, ast.Attribute) and t.attr == "_tts_playing_since":
                    stamped = True
        self.assertTrue(stamped, "_tts_playing_since must be assigned")


class _EndWatchdog(BaseException):
    """End a single deterministic watchdog tick, including error paths."""


def _run_watchdog(payload, *, managed=True, unavailable=False, replace_lease=False, refresh_legacy=False):
    from types import SimpleNamespace
    import json
    import threading

    _, tree = _load()
    fn = _find_fn(tree, "_tts_playing_watchdog")
    assert fn is not None, "stuck-latch watchdog missing"
    lease = SimpleNamespace(endpoint="http://lease-fixture.invalid")
    state = SimpleNamespace(clears=[], requests=[], sleeps=[], selected_reads=[])
    pipe = SimpleNamespace(
        _tts_lease=lease if managed else None,
        _tts_endpoint="http://legacy-fixture.invalid",
        _tts_playing_since=100.0,
        _tts_state_lock=threading.RLock(),
        barge_in=SimpleNamespace(is_playing=True),
    )
    def clear(playing):
        state.clears.append(playing)
        pipe.barge_in.is_playing = playing
    pipe.set_tts_playing = clear

    class Reply:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self):
            return json.dumps(payload).encode()

    def request(url, *, timeout):
        state.requests.append(url)
        if unavailable:
            raise OSError("fixture endpoint unavailable")
        if replace_lease:
            pipe._tts_lease = SimpleNamespace(endpoint="http://new-turn-fixture.invalid")
            pipe._tts_playing_since = 450.0
        if refresh_legacy:
            pipe._tts_endpoint = "http://new-legacy-fixture.invalid"
            pipe._tts_playing_since = 450.0
        return Reply()

    def sleep(seconds):
        state.sleeps.append(seconds)
        if len(state.sleeps) > 1:
            raise _EndWatchdog()

    def selected():
        state.selected_reads.append(True)
        return "http://newly-selected-fixture.invalid"

    callbacks = []
    def make_thread(*, target, **kwargs):
        return SimpleNamespace(start=lambda: callbacks.append(target))
    scope = {
        "_TTS_WATCHDOG_STARTED": False, "PIPELINE": pipe,
        "TTS_PLAYING_STUCK_S": 30.0,
        "time": SimpleNamespace(time=lambda: 500.0, sleep=sleep),
        "threading": SimpleNamespace(Thread=make_thread),
        "urllib": SimpleNamespace(request=SimpleNamespace(urlopen=request)),
        "json": json, "_selected_tts_base": selected,
        "logger": SimpleNamespace(warning=lambda *args, **kwargs: None),
    }
    module = ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[]))
    exec(compile(module, MAIN, "exec"), scope)
    scope["_tts_playing_watchdog"]()
    assert len(callbacks) == 1
    with pytest.raises(_EndWatchdog):
        callbacks[0]()
    state.pipeline = pipe
    return state


def test_watchdog_uses_current_lease_endpoint_and_explicit_idle_truth():
    state = _run_watchdog({"playing": False, "busy": False,
                           "pending_segments": 0, "waiting_gap": False})
    assert state.requests == ["http://lease-fixture.invalid/playing"]
    assert not state.selected_reads
    assert state.clears == [False]
    assert not state.pipeline.barge_in.is_playing


def test_watchdog_uses_frozen_legacy_endpoint_without_a_lease():
    state = _run_watchdog({"playing": False}, managed=False)
    assert state.requests == ["http://legacy-fixture.invalid/playing"]
    assert not state.selected_reads
    assert state.clears == [False]


@pytest.mark.parametrize("payload", [
    {}, [], {"playing": None}, {"playing": "false"},
    {"playing": True}, {"playing": False, "busy": True},
    {"playing": False, "pending_segments": 2},
    {"playing": False, "waiting_gap": True},
])
def test_watchdog_never_clears_missing_invalid_or_busy_state(payload):
    state = _run_watchdog(payload)
    assert state.clears == []
    assert state.pipeline.barge_in.is_playing


def test_watchdog_keeps_latch_when_endpoint_is_unreachable():
    state = _run_watchdog(None, unavailable=True)
    assert state.clears == []
    assert state.pipeline._tts_playing_since == 100.0


def test_watchdog_does_not_clear_a_replacement_lease_from_old_idle_response():
    state = _run_watchdog({"playing": False}, replace_lease=True)
    assert state.clears == []
    assert state.pipeline.barge_in.is_playing
    assert state.pipeline._tts_playing_since == 450.0


def test_watchdog_does_not_clear_a_refreshed_legacy_latch_from_old_idle_response():
    state = _run_watchdog({"playing": False}, managed=False, refresh_legacy=True)
    assert state.requests == ["http://legacy-fixture.invalid/playing"]
    assert state.clears == []
    assert state.pipeline.barge_in.is_playing
    assert state.pipeline._tts_playing_since == 450.0


if __name__ == "__main__":
    unittest.main()
