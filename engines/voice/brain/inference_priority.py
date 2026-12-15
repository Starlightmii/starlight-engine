"""In-process cooperative priority for a shared local inference slot."""
from contextlib import contextmanager
import os
import threading
import time

def enabled():
    return os.getenv("STARLIGHT_EXPERIMENTAL_BACKGROUND_REASONING")=="1"

class PriorityBusy(RuntimeError):pass
class LeaseEnded(RuntimeError):pass

class Broker:
    def __init__(self,grace=.20,foreground_timeout=3.0):
        self.cv=threading.Condition()
        self.foregrounds=0
        self.lease=None
        self.idle_since=time.monotonic()
        self.grace=grace
        self.foreground_timeout=foreground_timeout
        self.local=threading.local()

    def in_foreground(self):
        return bool(getattr(self.local,"foreground",0))

    def in_background(self):
        return bool(getattr(self.local,"background",False))

    @contextmanager
    def foreground(self):
        if self.in_background():
            raise PriorityBusy("A background lease cannot become foreground")
        if self.in_foreground():
            self.local.foreground+=1
            try:yield
            finally:self.local.foreground-=1
            return
        with self.cv:
            self.foregrounds+=1
            try:
                if self.lease is not None:self.lease.set()
                if not self.cv.wait_for(lambda:self.lease is None,self.foreground_timeout):
                    raise PriorityBusy("Background inference did not release its client lease")
            except BaseException:
                self.foregrounds-=1
                if not self.foregrounds:self.idle_since=time.monotonic()
                self.cv.notify_all()
                raise
        self.local.foreground=1
        try:yield
        finally:
            self.local.foreground=0
            with self.cv:
                self.foregrounds-=1
                if not self.foregrounds:self.idle_since=time.monotonic()
                self.cv.notify_all()

    @contextmanager
    def background(self,cancelled,deadline):
        if self.in_foreground() or self.in_background():
            raise PriorityBusy("Nested background admission is not allowed")
        with self.cv:
            while True:
                now=time.monotonic()
                if cancelled() or now>=deadline:raise LeaseEnded("Background admission ended")
                if not self.foregrounds and self.lease is None and now-self.idle_since>=self.grace:
                    lease=threading.Event()
                    self.lease=lease
                    break
                self.cv.wait(min(.10,max(.001,deadline-now)))
        self.local.background=True
        try:yield lease
        finally:
            self.local.background=False
            with self.cv:
                if self.lease is lease:self.lease=None
                self.idle_since=time.monotonic()
                self.cv.notify_all()

    def snapshot(self):
        with self.cv:
            return {"foreground_turns":self.foregrounds,
                    "background_lease":self.lease is not None,
                    "preempt_requested":bool(self.lease and self.lease.is_set())}

BROKER=Broker()

@contextmanager
def provider_admission(name):
    if enabled() and name=="local" and not BROKER.in_background():
        with BROKER.foreground():yield
    else:yield
