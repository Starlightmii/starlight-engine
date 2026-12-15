"""Bounded public progress, independent of blocking inference and tool calls.

This is a runtime observer, not an agent, a semantic router or a second model
request. One turn shares a rate limit across all observed phases. No tool
arguments, private outputs or model reasoning are sent to speech.
"""
from contextlib import contextmanager
import threading
import time


class ProgressPulse:
    FIRST_DELAY = 5.0
    INTERVAL = 12.0
    MAX_UPDATES = 1

    def __init__(self, notify, cancelled, *, clock=time.monotonic):
        self._notify = notify
        self._cancelled = cancelled
        self._clock = clock
        self._lock = threading.Lock()
        self._sent = 0
        self._last = None
        self._phase = None

    def _is_cancelled(self):
        try:
            return bool(self._cancelled())
        except Exception:
            return True  # never narrate when ownership cannot be verified

    def emit(self, text, *, phase=None):
        if not text or not self._notify or self._is_cancelled():
            return False
        with self._lock:
            if phase is not None and (phase.is_set() or self._phase is not phase):
                return False
            now = self._clock()
            if self._sent >= self.MAX_UPDATES:
                return False
            if self._last is not None and now-self._last < self.INTERVAL:
                return False
            self._last = now
            self._sent += 1
        # Never hold the lock across an external callback. A callback which
        # already started may finish after the phase, but the turn-scoped
        # speech queue rejects cancelled/closed/superseded progress.
        if (phase is not None and phase.is_set()) or self._is_cancelled():
            return False
        try:
            self._notify(text)
        except Exception:
            pass
        return True

    @contextmanager
    def during(self, text):
        if not text or not self._notify or self._is_cancelled():
            yield
            return
        stop = threading.Event()
        with self._lock:
            active = self._sent < self.MAX_UPDATES
            if active:
                self._phase = stop
        if not active:
            yield
            return

        def watch():
            delay = self.FIRST_DELAY
            while not stop.is_set():
                with self._lock:
                    if self._phase is not stop or self._sent >= self.MAX_UPDATES:
                        return
                    if self._last is not None:
                        delay = max(delay, self.INTERVAL-(self._clock()-self._last))
                if stop.wait(max(0.001,delay)) or self._is_cancelled():
                    return
                self.emit(text,phase=stop)
                delay = self.INTERVAL

        worker = threading.Thread(target=watch,name="agent-progress",daemon=True)
        worker.start()
        try:
            yield
        finally:
            stop.set()
            with self._lock:
                if self._phase is stop:
                    self._phase = None
            # Do not join: speech delivery/logging must not block the brain.


def observed_failure(name,result,receipt):
    """Public factual event only, never raw paths, arguments, or output."""
    check=result.get("artifact_check")
    if isinstance(check,dict) and check.get("matched") is False:
        return "The saved file did not pass validation."
    if receipt.get("status")!="error":
        return None
    code=result.get("returncode")
    if type(code) is int and code!=0 and -255<=code<=255:
        subject="The application" if name=="open_terminal" else "The command"
        return f"{subject} exited with code {code}."
    if result.get("execution_started") is False:
        return "The requested operation was rejected before it started."
    return None
