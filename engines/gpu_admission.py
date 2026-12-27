"""Shared conservative GPU admission policy for optional voice work.

Required speech and user-selected model configuration are never changed by
this module. Headroom thresholds are policy defaults, not measured peak
allocation requirements. Unknown telemetry fails closed for optional work.
"""
from collections import Counter
import json
import subprocess
import threading
import time
import urllib.request

LOW_MIB=1024
RECOVER_MIB=1280
COLD_MIB=1920
FRESH_SECONDS=8.0


def valid_mib(value):
    return type(value) is int and 0<=value<=1024*1024


def gpu_sample():
    try:
        from gpu_telemetry import resource_sample
        current=resource_sample()
        if current is not None:
            return current
    except ImportError:
        pass
    try:
        raw=subprocess.check_output(["nvidia-smi","--query-gpu=memory.used,memory.free,memory.total,utilization.gpu",
                      "--format=csv,noheader,nounits"],text=True,timeout=2)
        rows=raw.strip().splitlines()
        # Never price work using a different card's free memory.
        if len(rows)!=1:return None
        used,free,total,util=map(int,rows[0].split(","))
        if not all(valid_mib(v) for v in (used,free,total)) or not total or used+free>total or not 0<=util<=100:
            return None
        return {"used_mib":used,"free_mib":free,"total_mib":total,"util_pct":util,"source":"nvidia-smi"}
    except (OSError,ValueError,subprocess.SubprocessError):return None


_KNOWN_TTS_ENGINES = {"gsv_lite", "starlight-gsv2-ggml", "starlight_ggml"}
_NATIVE_TTS_ENGINES = {"starlight-gsv2-ggml", "starlight_ggml"}
_NATIVE_DEFAULT_ALIASES = {
    "qiqi": "qiqi",
    "moonlight": "qiqi",
    "zero_two": "zero_two",
    "hutao": "zero_two",
    "hu_tao": "zero_two",
    "mi": "zero_two",
}


def tts_sample(base):
    try:
        with urllib.request.urlopen(base+"/health",timeout=.8) as response:
            value=json.load(response)
        if not isinstance(value,dict) or value.get("engine") not in _KNOWN_TTS_ENGINES:return None
        return value
    except (OSError,ValueError):return None


def optional_allowed(kind,free):
    return valid_mib(free) and free >= (COLD_MIB if kind=="cold" else RECOVER_MIB)


def playback_idle(value):
    return (isinstance(value,dict) and value.get("busy") is False
            and value.get("active_playbacks")==0 and not value.get("pending")
            and not value.get("waiting_gap"))


class Governor:
    def __init__(self,*,clock=time.monotonic):
        self._clock=clock
        self._lock=threading.Lock()
        self._sample=None
        self._sequence=0
        self._at=None
        self._pressure=True
        self._recovery=0
        self._cold_samples=0
        self._active=None
        self._last_attempt=None
        self._counts=Counter()
        self._last="unmeasured"

    def observe(self,gpu,health,*,sampled_at=None):
        """Called only by resource monitor, never the microphone thread."""
        health=health if isinstance(health,dict) else {}
        gpu=gpu if isinstance(gpu,dict) else {}
        native=health.get("engine") in _NATIVE_TTS_ENGINES
        gpu_free,cuda_free=gpu.get("free_mib"),health.get("cuda_free_mb")
        if valid_mib(gpu_free) and valid_mib(cuda_free):
            free=min(gpu_free,cuda_free)
        elif native and valid_mib(gpu_free) and "cuda_free_mb" not in health:
            free=gpu_free
        else:
            free=None
        loaded=health.get("voices_loaded")
        loaded=tuple(v for v in loaded if isinstance(v,str)) if isinstance(loaded,list) else ()
        aliases=health.get("voice_aliases")
        if isinstance(aliases,dict):
            aliases={k:v for k,v in aliases.items() if isinstance(k,str) and isinstance(v,str)}
        elif native:
            aliases={k:v for k,v in _NATIVE_DEFAULT_ALIASES.items() if v in loaded}
            for v in loaded:
                aliases.setdefault(v,v)
        else:
            aliases={}
        ready=health.get("ready") is True
        guard=health.get("speculative_preload_guard") is True if "speculative_preload_guard" in health else (native and ready)
        idle=playback_idle(health.get("playback")) if "playback" in health else (native and ready and health.get("status")=="ok")
        sample={"gpu":dict(gpu),"free_mib":free,"resident":loaded,"aliases":aliases,
                "ready":ready,"status":health.get("status"),
                "guard":guard,
                "idle":idle,
                "health_known":bool(health)}
        with self._lock:
            now=self._clock()
            when=now if sampled_at is None else sampled_at
            if self._at is not None and when<self._at:return
            if not (0<=now-when<=FRESH_SECONDS):
                self._pressure=True;self._recovery=0;self._cold_samples=0
                self._at=None;self._sample=None
                return
            if not self._fresh():
                self._pressure=True;self._recovery=0;self._cold_samples=0
            self._sequence+=1
            self._sample=sample;self._at=when
            if free is None or free<LOW_MIB:
                self._pressure=True;self._recovery=0
            elif free>=RECOVER_MIB:
                self._recovery=min(2,self._recovery+1)
                if self._recovery>=2:self._pressure=False
            else:self._recovery=0
            self._cold_samples=min(2,self._cold_samples+1) if optional_allowed("cold",free) else 0

    def _fresh(self):
        return self._at is not None and 0<=self._clock()-self._at<=FRESH_SECONDS

    def snapshot(self):
        with self._lock:
            sample=self._sample or {}
            fresh=self._fresh()
            return {"fresh":fresh,"sample_sequence":self._sequence,"free_mib":sample.get("free_mib") if fresh else None,
                    "sample_age_s":round(max(0,self._clock()-self._at),2) if self._at is not None else None,
                    "pressure":self._pressure if fresh else True,
                    "resident":list(sample.get("resident",())) if fresh else [],
                    "tts_health_known":fresh and sample.get("health_known",False),
                    "gpu":dict(sample.get("gpu",{})) if fresh else {},
                    "optional_inflight":self._active is not None,
                    "cold_preload_ready":bool(fresh and not self._pressure and self._cold_samples>=2
                                               and sample.get("guard") and sample.get("idle")),
                    "last_decision":self._last,"counts":dict(self._counts),
                    "thresholds_mib":{"low":LOW_MIB,"recover":RECOVER_MIB,"cold":COLD_MIB}}

    def _decision(self,voice,turn_id,kind):
        if not self._fresh() or self._sample is None:return "unknown"
        s=self._sample
        canonical=s["aliases"].get(voice)
        if not canonical:return "unknown_voice"
        warm=s["ready"] and canonical in s["resident"]
        if kind=="cold" and warm:return "resident"
        if turn_id is None:return "no_turn"
        if self._active is not None:return "busy"
        if self._pressure or not optional_allowed(kind,s["free_mib"]):return "pressure"
        if not s["guard"]:return "unsupported"
        if not s["idle"] or s["status"]=="loading":return "busy"
        if kind=="cold":
            if self._cold_samples<2:return "recovering"
            if self._last_attempt==turn_id:return "duplicate"
        elif not warm:return "cold"
        return "admit"

    def _record(self,status):
        self._last=status;self._counts[status]+=1

    def consider(self,voice,turn_id=None):
        """Cache-only observation, no thread or GPU work."""
        with self._lock:
            result=self._decision(voice,turn_id,"cold")
            self._record(result)
            return result

    def allow_prepare(self,voice,turn_id):
        with self._lock:
            result=self._decision(voice,turn_id,"prepare")
            self._record("prepare_"+result)
            return result=="admit"

    def request(self,voice,turn_id,send,cancelled=lambda:False):
        if cancelled():return "cancelled"
        with self._lock:
            result=self._decision(voice,turn_id,"cold")
            self._record(result)
            if result!="admit":return result
            self._active=turn_id;self._last_attempt=turn_id
        def work():
            try:
                if cancelled():result="cancelled"
                else:
                    receipt=send(voice,turn_id)
                    result="server_"+str(receipt.get("status","unknown")) if isinstance(receipt,dict) else "server_unknown"
                    # A server receipt is not a fresh memory/voice sample.
                    # Invalidate it after a load attempt; wait for monitor.
                    if isinstance(receipt,dict) and receipt.get("status") in ("loaded","error"):
                        with self._lock:
                            self._at=None;self._pressure=True;self._recovery=0;self._cold_samples=0
            except Exception:result="unavailable"
            finally:
                with self._lock:
                    self._active=None
                    self._record(result)
        try:threading.Thread(target=work,name="gpu-optional-preload",daemon=True).start()
        except Exception:
            with self._lock:self._active=None;self._record("unavailable")
            return "unavailable"
        return "admit"

GOVERNOR=Governor()
