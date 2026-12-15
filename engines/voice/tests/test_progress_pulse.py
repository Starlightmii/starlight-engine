"""Concurrency and lifecycle tests for the public progress observer."""
import threading
import time
from brain.progress import ProgressPulse


def pulse(notify,cancelled=lambda:False):
    p=ProgressPulse(notify,cancelled)
    p.FIRST_DELAY=.02
    p.INTERVAL=.04
    return p


def test_only_one_update_inside_one_slow_operation():
    seen=[]
    done=threading.Event()
    def notify(text):
        seen.append(text)
        done.set()
    p=pulse(notify)
    with p.during("running"):
        assert done.wait(1)
        time.sleep(.12)
    with p.during("finalizing"):
        assert not p.emit("third")
    assert seen==["running"]


def test_quick_operation_does_not_speak():
    seen=[]
    p=pulse(seen.append)
    with p.during("running"):
        pass
    time.sleep(.08)
    assert seen==[]


def test_cancelled_operation_suppresses_late_updates():
    seen=[]
    cancel=threading.Event()
    p=pulse(seen.append,cancel.is_set)
    with p.during("running"):
        cancel.set()
        time.sleep(.08)
    assert seen==[]


def test_phase_exit_does_not_wait_for_speech_callback():
    entered=threading.Event()
    release=threading.Event()
    done=threading.Event()
    def notify(text):
        entered.set()
        release.wait(2)
    p=pulse(notify)
    def operation():
        with p.during("running"):
            assert entered.wait(1)
        done.set()
    t=threading.Thread(target=operation,daemon=True)
    t.start()
    try:
        assert done.wait(.5)
    finally:
        release.set()
        t.join(2)


def test_shared_single_update_limit_applies_to_direct_and_delayed_updates():
    seen=[]
    p=pulse(seen.append)
    assert p.emit("first")
    assert not p.emit("too soon")
    with p.during("second"):
        time.sleep(.12)
    assert seen==["first"]
    assert not p.emit("third")


def test_no_message_means_no_timer_and_no_speech():
    seen=[]
    p=pulse(seen.append)
    with p.during(None):
        time.sleep(.08)
    assert not p.emit(None)
    assert not seen


def test_no_callback_and_cancellation_errors_are_safe():
    p=pulse(None)
    with p.during("silent"):
        assert not p.emit("silent")
    def failed_check():
        raise RuntimeError("unavailable")
    p=pulse(lambda _:None,failed_check)
    with p.during("silent"):
        assert not p.emit("silent")


def test_event_progress_describes_only_observed_failure():
    from brain.progress import observed_failure
    assert observed_failure("terminal",{"returncode":7,"output":"PRIVATE"}, {"status":"error"})=="The command exited with code 7."
    assert observed_failure("write_file",{"artifact_check":{"matched":False,"issue":"PRIVATE"}},{"status":"completed"})=="The saved file did not pass validation."
    assert observed_failure("calculator",{"result":42},{"status":"completed"}) is None
    assert observed_failure("terminal",{"error":"PRIVATE"},{"status":"error"}) is None
