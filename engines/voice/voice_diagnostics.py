"""Bounded, transcript-free voice diagnostics for the local console."""
from __future__ import annotations

from collections import deque
import math
import threading
import time

THRESHOLDS_MS={"asr_ms":900,"endpoint_ms":1000,"first_reply_ms":2000,"first_audio_out_ms":3000}
_LABELS={"asr_ms":"Speech recognition","endpoint_ms":"End-of-speech detection",
         "first_reply_ms":"First model reply","first_audio_out_ms":"First audio queued"}
_FAILURES={"too_short":"Audio capture was too short to transcribe.",
           "quiet":"Input was too quiet for the speech gate.",
           "speaker_rejected":"Speaker verification rejected this microphone turn.",
           "asr_empty":"Speech recognition produced no usable text.",
           "asr_backend_unavailable":"The recognizer did not answer; this was not an empty microphone turn.",
           "wake_miss":"Speech did not pass the wake check.",
           "asr_retry":"Live recognition stalled; Starlight tried the captured audio again.",
           "error":"The microphone turn failed in the voice pipeline."}


def number(value):
    return (float(value) if type(value) in (float,int) and math.isfinite(value) and value>=0
            else None)


class VoiceDiagnostics:
    def __init__(self):
        self._lock=threading.Lock()
        self._turns=deque(maxlen=24)
        self._alerts=deque(maxlen=16)

    def record(self,outcome,*,capture_ms=None,endpoint_ms=None,source=None,stages=None,since_ready_ms=None,retried=False,now=None):
        now=time.time() if now is None else now
        fields={k:number(v) for k,v in (("capture_ms",capture_ms),("endpoint_ms",endpoint_ms),
                                      ("end_to_end_ms",since_ready_ms))}
        stages=stages or {}
        for key,value in (("asr_ms",stages.get("asr_ms")),("first_reply_ms",stages.get("llm_ttft_ms")),
                          ("tts_first_sentence_ms",stages.get("tts_first_sentence_ms")),
                          ("first_audio_out_ms",stages.get("first_audio_queued_ms",stages.get("first_audio_out_ms")))):
            fields[key]=number(value)
        row={"ts":now,"outcome":outcome,"stage_ms":{k:round(v) for k,v in fields.items() if v is not None}}
        if endpoint_ms is not None:row["capture_end_reason"]="vad_silence"
        if source in ("streaming","batch","batch_retry"):row["asr_source"]=source
        alerts=[]
        if outcome in _FAILURES:
            alerts.append((outcome,"error" if outcome in ("error","asr_backend_unavailable") else "warn",_FAILURES[outcome]))
        if retried:
            alerts.append(("asr_retry","warn",_FAILURES["asr_retry"]))
        for key,limit in THRESHOLDS_MS.items():
            ms=row["stage_ms"].get(key)
            if ms is not None and ms>=limit:
                alerts.append((key,"warn",f"{_LABELS[key]}: {ms:,} ms (slow)."))
        with self._lock:
            self._turns.append(row)
            for key,level,message in alerts:
                self._alerts.append({"level":level,"key":key,"message":message,"ts":now})

    def snapshot(self):
        with self._lock:
            return {"latest":self._turns[-1] if self._turns else None,
                    "recent_audio_turns":len(self._turns),"alerts":list(reversed(self._alerts)),
                    "thresholds_ms":dict(THRESHOLDS_MS)}


VOICE_DIAGNOSTICS=VoiceDiagnostics()
