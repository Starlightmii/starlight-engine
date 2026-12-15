"""Acoustic-phase-aware interruption for a reserved, silent speech turn.

This gate consumes existing FireRed decisions, not another VAD model. A
fresh quiet boundary followed by sustained speech avoids treating the
previous utterance's tail as a new interruption. All timing is derived
from captured samples, not wall time or the number of Python callbacks.
"""
from collections import deque


class QuietInterruptGate:
    def __init__(self,*,sample_rate=16000,quiet_ms=160,speech_ms=240,lead_ms=160):
        self.quiet_needed=round(sample_rate*quiet_ms/1000)
        self.speech_needed=round(sample_rate*speech_ms/1000)
        self.lead_limit=round(sample_rate*lead_ms/1000)
        self.max_frame=round(sample_rate*.2)
        self.reset()

    def reset(self):
        self.armed=False
        self.quiet=0
        self.voiced=0
        self.lead=deque()
        self.lead_samples=0
        self.speech=[]
        self.fired=False

    def feed(self,chunk,is_speech):
        """Return pre-roll EXCLUDING this frame on one fresh speech onset.

        The normal capture loop appends the current frame exactly once
        after the interrupt handler opens its new command buffer.
        """
        n=len(chunk)
        if not 0<n<=self.max_frame:
            self.reset()
            return None
        if self.fired:return None
        if not is_speech:
            if self.voiced:
                self.lead.clear()
                self.lead_samples=0
            self.voiced=0
            self.speech.clear()
            self.quiet=min(self.quiet_needed,self.quiet+n)
            if self.quiet>=self.quiet_needed:self.armed=True
            if self.lead_limit:
                tail=chunk[-self.lead_limit:].copy()
                self.lead.append(tail)
                self.lead_samples+=len(tail)
                while self.lead_samples>self.lead_limit:
                    self.lead_samples-=len(self.lead.popleft())
            return None
        if not self.armed:
            self.quiet=0
            self.lead.clear()
            self.lead_samples=0
            return None
        self.voiced+=n
        self.quiet=0
        if self.voiced>=self.speech_needed:
            pre=list(self.lead)+self.speech
            self.reset()
            self.fired=True
            return pre
        self.speech.append(chunk.copy())
        return None


class NativeInterruptGate:
    """Sample-clocked VAD onset on an already echo-cancelled stream.

    Keep only a bounded speech prefix. The current triggering frame is
    intentionally excluded: the caller adds it through the normal capture
    path. These thresholds are conservative initial tuning, not a physical
    acoustic guarantee.
    """
    def __init__(self,rate=16000,warmup_ms=80,speech_ms=160):
        self.warmup=rate*warmup_ms//1000
        self.required=rate*speech_ms//1000
        self.max_frame=rate//5
        self.reset()

    def reset(self):
        self.elapsed=0
        self.voiced=0
        self.prefix=[]
        self.fired=False

    def feed(self,chunk,speech,rms):
        n=len(chunk)
        if self.fired:return None
        if not 0<n<=self.max_frame:
            self.reset()
            return None
        self.elapsed+=n
        if self.elapsed<=self.warmup:
            return None
        if not speech or not .012<=rms<=1.0:
            self.voiced=0
            self.prefix.clear()
            return None
        self.voiced+=n
        if self.voiced>=self.required:
            self.fired=True
            return self.prefix
        self.prefix.append(chunk.copy())
        return None
