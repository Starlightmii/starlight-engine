"""Turn-scoped, bounded speech scheduling.

One synthesis worker per spoken turn, plus an optional cancellation
observer. Text generation is never blocked by a queue of TTS sentences.
Only the worker assigns sequence numbers, after dropping stale progress.
The TTS server remains the sole playback owner.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import re
import threading
import time
from turn_taking import QuietInterruptGate, NativeInterruptGate

MAX_PENDING=24
MAX_CHARS=6000
MAX_SEGMENT=240
PROGRESS_TTL=3.0

@dataclass(eq=False)
class SpeechLease:
    turn_id:int
    cancelled:threading.Event=field(default_factory=threading.Event)
    listen:bool=True
    # A reservation is NOT acoustic playback. Once a /say may have been
    # submitted, fall back to the existing conservative echo guard.
    audio_possible:threading.Event=field(default_factory=threading.Event)
    quiet_gate:QuietInterruptGate=field(default_factory=QuietInterruptGate)
    native_gate:NativeInterruptGate=field(default_factory=NativeInterruptGate)
    # A turn id belongs to one server, even if the saved selection changes.
    endpoint:str|None=None

class SentenceBuffer:
    """Segment natural speech without changing the original text response."""
    def __init__(self):
        self.buffer=""
    def feed(self,chunk):
        self.buffer+=chunk
        # Do not mistake a token ending in a decimal point for a whole
        # sentence. Wait for whitespace, or flush at end of generation.
        pieces=re.split(r"(?<=[.!?。！？])\s+|\n+",self.buffer)
        self.buffer=pieces.pop()
        out=[]
        for piece in pieces:
            out.extend(self._split(piece))
        while len(self.buffer)>MAX_SEGMENT:
            pos=self.buffer.rfind(" ",0,MAX_SEGMENT+1)
            if pos<MAX_SEGMENT//2:pos=MAX_SEGMENT
            out.append(self.buffer[:pos])
            self.buffer=self.buffer[pos:].lstrip()
        return out
    @staticmethod
    def _split(text):
        parts=[]
        while len(text)>MAX_SEGMENT:
            pos=text.rfind(" ",0,MAX_SEGMENT+1)
            if pos<MAX_SEGMENT//2:pos=MAX_SEGMENT
            parts.append(text[:pos]);text=text[pos:].lstrip()
        if text.strip():parts.append(text)
        return parts
    def flush(self):
        out=self._split(self.buffer)
        self.buffer=""
        return out

class TurnWatch:
    """Observe a server turn without blocking the inference/tool thread."""
    def __init__(self,probe,local_cancelled,on_cancel,interval=.2):
        self._probe=probe
        self._local=local_cancelled
        self._on_cancel=on_cancel
        self._interval=interval
        self._closed=threading.Event()
        self._cancelled=threading.Event()
        self._thread=threading.Thread(target=self._run,name="speech-turn-watch",daemon=True)
        self._thread.start()
    def cancelled(self):
        return self._cancelled.is_set() or self._local()
    def _run(self):
        while not self._closed.is_set():
            try:
                stopped=self.cancelled() or self._probe()
            except Exception:
                stopped=False  # server remains authoritative about enqueue
            if stopped:
                self._cancelled.set()
                if not self._closed.is_set():self._on_cancel()
                return
            self._closed.wait(self._interval)
    def close(self):
        self._closed.set()

@dataclass
class Segment:
    text:str
    progress:bool
    added:float

class SpeechTurn:
    """Single-producer/multi-producer safe synthesis queue with bounded work.

    The producer can be the model stream or a progress timer. Pending
    progress is expendable; final text is retained in the chat independently
    of the bounded speech queue. On an ambiguous send failure the scheduler
    stops rather than repeat audio or submit more segments after a gap.
    """
    def __init__(self,send,cancelled,emit=lambda *args:None,*,max_chars=MAX_CHARS,max_pending=MAX_PENDING,clock=time.monotonic,preserve_first=False,progress_idle=None):
        self._send=send
        self._cancelled=cancelled
        self._emit=emit
        self._clock=clock
        self._max_chars=max_chars
        self._max_pending=max_pending
        self._preserve_first=preserve_first
        self._progress_idle=progress_idle
        self._progress_queued=0
        self._cv=threading.Condition()
        self._queue=deque()
        self._closed=False
        self._stop=False
        self._worker=None
        self._done=threading.Event()
        self._final=False
        self._accepted_chars=0
        self._sent=0
        self._queued=0
        self._dropped_progress=0
        self._limited=False
        self._error=None
        self._remote_cancelled=False
    def _event(self,name,data):
        try:self._emit(name,data)
        except Exception:pass
    def submit(self,text,*,progress=False):
        text=text.strip()
        if not text or not any(ch.isalnum() for ch in text):return False
        if self._cancelled():return False
        with self._cv:
            if self._closed or self._stop:return False
            if progress and self._final:
                self._dropped_progress+=1
                return False
            # Keep at most one pending progress update. Once an actual
            # response exists, do not waste synthesis on stale narration.
            kept=deque(x for x in self._queue if not x.progress)
            self._dropped_progress+=len(self._queue)-len(kept)
            self._queue=kept
            if not progress:self._final=True
            if not progress and (self._limited or self._accepted_chars+len(text)>self._max_chars):
                self._limited=True
                return False
            if len(self._queue)>=self._max_pending:
                if progress:self._dropped_progress+=1
                else:self._limited=True
                return False
            if not progress:self._accepted_chars+=len(text)
            # Combine short adjacent pending final fragments, not the
            # first segment already being synthesized.
            preserve=(self._preserve_first and self._sent==0 and len(self._queue)==1)
            if not progress and self._queue and not self._queue[-1].progress and not preserve:
                tail=self._queue[-1]
                if len(tail.text)+1+len(text)<=MAX_SEGMENT:
                    tail.text+=" "+text
                    self._cv.notify()
                    return True
            self._queue.append(Segment(text,progress,self._clock()))
            if self._worker is None:
                self._worker=threading.Thread(target=self._run,name="speech-synthesis",daemon=True)
                self._worker.start()
            self._cv.notify()
            return True
    def finish(self):
        with self._cv:
            self._closed=True
            if self._worker is None:self._done.set()
            self._cv.notify_all()
    def stop(self,reason=None):
        with self._cv:
            self._stop=True
            self._closed=True
            self._queue.clear()
            if reason and not self._error:self._error=reason
            if self._worker is None:self._done.set()
            self._cv.notify_all()
    def wait(self,timeout):
        return self._done.wait(max(0,timeout))
    def snapshot(self):
        with self._cv:
            return {"sent":self._sent,"queued":self._queued,"pending":len(self._queue),
                    "limited":self._limited,"dropped_progress":self._dropped_progress,
                    "progress_queued":self._progress_queued,
                    "error":self._error,"remote_cancelled":self._remote_cancelled,"done":self._done.is_set()}
    def _run(self):
        try:
            while True:
                with self._cv:
                    while not self._queue and not self._closed and not self._stop:
                        self._cv.wait(.2)
                    if self._stop or (self._closed and not self._queue):return
                    seg=self._queue.popleft()
                    if seg.progress and (self._final or self._clock()-seg.added>PROGRESS_TTL):
                        self._dropped_progress+=1
                        continue
                if self._cancelled():
                    self.stop()
                    return
                if seg.progress and self._sent and self._progress_idle is not None:
                    try:idle=bool(self._progress_idle())
                    except Exception:idle=False
                    if not idle:
                        with self._cv:self._dropped_progress+=1
                        continue
                if self._cancelled():self.stop();return
                with self._cv:
                    if self._stop:return
                    if seg.progress and (self._final or self._clock()-seg.added>PROGRESS_TTL):
                        self._dropped_progress+=1
                        continue
                    seq=self._sent
                    self._sent+=1
                self._event("tts_say_"+str(seq),{"text":seg.text[:60],"progress":seg.progress,
                    "queue_wait_ms":round((self._clock()-seg.added)*1000,1)})
                try:
                    result=self._send(seg.text,seq)
                    if not isinstance(result,dict):raise RuntimeError("Invalid speech receipt")
                    if result.get("status")=="cancelled":
                        with self._cv:self._remote_cancelled=True
                    if self._cancelled() or result.get("status")=="cancelled":
                        self.stop()
                        self._event("tts_cancelled_"+str(seq),{"progress":seg.progress})
                        return
                    if not result.get("played"):
                        self._event("tts_skipped_"+str(seq),{"status":result.get("status"),"progress":seg.progress})
                        self.stop("speech not accepted")
                        return
                    with self._cv:
                        if self._stop:return
                        self._queued+=1
                        if seg.progress:self._progress_queued+=1
                    self._event("tts_done_"+str(seq),{**result,"progress":seg.progress})
                except Exception as exc:
                    self._event("tts_error_"+str(seq),{"error":type(exc).__name__})
                    self.stop("speech send failed: "+type(exc).__name__)
                    return
        finally:
            self._done.set()
