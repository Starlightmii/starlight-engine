"""Ephemeral, exact-stream Pulse/PipeWire TTS reference capture.

Never records a microphone or the mixed desktop monitor. The stream index
must belong to our tagged, same-UID paplay process. No raw data is written.
"""
import json
import os
from pathlib import Path
import selectors
import subprocess
import threading
import time
import numpy as np

CLIENT="Starlight TTS"
STREAM="starlight.tts.reference.v1"


def _identity(pid):
    try:
        proc=Path("/proc")/str(int(pid))
        if proc.stat().st_uid!=os.getuid():return None
        if (proc/"exe").resolve(strict=True).name not in ("paplay","pacat"):
            return None
        row=(proc/"stat").read_text().rsplit(")",1)[1].split()
        if row[0]=="Z":return None
        return row[19]
    except (ValueError,IndexError,OSError,TypeError):return None


def _list(kind):
    return json.loads(subprocess.check_output(["pactl","-f","json","list",kind],
                                                timeout=1.5,stderr=subprocess.DEVNULL))


def select_stream(inputs,sinks,identity=_identity):
    candidates=[]
    for item in inputs:
        p=item.get("properties") or {}
        if (p.get("application.name")!=CLIENT or p.get("media.name")!=STREAM
                or item.get("corked") is True):continue
        pid=p.get("application.process.id")
        stamp=identity(pid)
        index=item.get("index")
        if stamp is None or type(index) is not int or index<0:continue
        sink=next((s for s in sinks if s.get("index")==item.get("sink")),None)
        monitor=sink.get("monitor_source") if sink else None
        if not isinstance(monitor,str) or not monitor.endswith(".monitor"):continue
        candidates.append((index,monitor,pid,stamp))
    return candidates[0] if len(candidates)==1 else None


class PlaybackReference:
    def __init__(self,feed,clear,active,rate=16000,chunk_ms=80):
        self.feed,self.clear,self.active=feed,clear,active
        self.rate=int(rate)
        self.frame_bytes=2*int(rate*chunk_ms/1000)
        if not 0<self.frame_bytes<=65536:raise ValueError("Invalid reference frame")
        self._stop=threading.Event()
        self._thread=None
        self._lock=threading.Lock()
        self._state="idle"
        self._frames=0
        self._last_frame=None

    def _mark(self,state):
        with self._lock:self._state=state

    def stats(self):
        with self._lock:
            age=None if self._last_frame is None else round(1000*(time.monotonic()-self._last_frame),1)
            return {"state":self._state,"frames":self._frames,"last_frame_age_ms":age,
                    "transport":"exact_pulse_stream"}

    def start(self):
        if self._thread and self._thread.is_alive():return
        self._stop.clear()
        self._thread=threading.Thread(target=self._loop,name="tts-reference",daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:self._thread.join(timeout=4)
        self.clear()

    def _wanted(self):
        return not self._stop.is_set() and bool(self.active())

    def _loop(self):
        try:
            while not self._stop.is_set():
                if not self._wanted():
                    self._mark("idle")
                    self._stop.wait(.10)
                    continue
                try:
                    target=select_stream(_list("sink-inputs"),_list("sinks"))
                    if target is None:
                        self._mark("waiting_stream")
                        self._stop.wait(.20)
                        continue
                    self._capture(target)
                except (OSError,ValueError,TypeError,subprocess.SubprocessError):
                    self._mark("unavailable")
                    self._stop.wait(.5)
        finally:
            self.clear()
            self._mark("stopped")

    def _capture(self,target):
        index,monitor,pid,stamp=target
        if not self._wanted() or _identity(pid)!=stamp:return
        # Crucially, never fall back to the default/mixed monitor if exact
        # stream monitoring is unavailable.
        argv=["parec","--device="+monitor,"--monitor-stream="+str(index),
              "--raw","--format=s16le","--rate="+str(self.rate),"--channels=1",
              "--latency-msec=40"]
        proc=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL)
        self._mark("attached")
        buffer=bytearray()
        try:
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout,selectors.EVENT_READ)
                checked=time.monotonic()
                while self._wanted() and proc.poll() is None:
                    now=time.monotonic()
                    if now-checked>=.25:
                        if _identity(pid)!=stamp:break
                        checked=now
                    if not sel.select(.08):continue
                    raw=os.read(proc.stdout.fileno(),8192)
                    if not raw:break
                    buffer.extend(raw)
                    while len(buffer)>=self.frame_bytes and self._wanted():
                        pcm=bytes(buffer[:self.frame_bytes])
                        del buffer[:self.frame_bytes]
                        self.feed(np.frombuffer(pcm,dtype="<i2"))
                        with self._lock:
                            self._frames+=1
                            self._last_frame=time.monotonic()
                            self._state="receiving"
        finally:
            if proc.poll() is None:proc.terminate()
            try:proc.wait(timeout=.5)
            except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=1)
            proc.stdout.close()
            self.clear()
            self._mark("waiting_stream" if self._wanted() else "idle")
