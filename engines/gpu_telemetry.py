"""Small NVIDIA driver queries for a single local card, with no CUDA context.

Drivers differ on whether used memory includes the system reservation. Use
total minus free minus reserved and display the reservation separately. Never derive per-process
memory from a change in global free memory. No model paths or process names.
"""
from __future__ import annotations

import atexit
import ctypes as F
import os
import threading
import time
from pathlib import Path

_MIB=1<<20
_LOCK=threading.Lock()
_client=None
_last_failure=None
_cached_process=None


class _Memory(F.Structure):
    _fields_=[("version",F.c_uint),("total",F.c_ulonglong),("reserved",F.c_ulonglong),
              ("free",F.c_ulonglong),("used",F.c_ulonglong)]


class _Utilization(F.Structure):
    _fields_=[("gpu",F.c_uint),("memory",F.c_uint)]


class _Process(F.Structure):
    _fields_=[("pid",F.c_uint),("used",F.c_ulonglong),("gpu_instance",F.c_uint),
              ("compute_instance",F.c_uint)]


def _check(code):
    if code:
        raise OSError("NVIDIA telemetry unavailable")


def _memory(memory,util):
    total,free,reserved=memory.total,memory.free,memory.reserved
    if (not total or free+reserved>total or memory.used>total
            or not 0<=util.gpu<=100 or not 0<=util.memory<=100):
        raise ValueError("Inconsistent device memory observation")
    used=total-free-reserved
    if min(abs(memory.used-used),abs(memory.used-(used+reserved)))>_MIB:
        raise ValueError("Inconsistent driver accounting")
    # Round the displayed values like nvidia-smi, floor available memory
    # to avoid admitting work on a rounded-up value at the threshold.
    mib=lambda v:(v+_MIB//2)//_MIB
    return {"total_mib":mib(total), "free_mib":free//_MIB, "reserved_mib":mib(reserved),
            "used_mib":mib(used), "util_pct":int(util.gpu),
            "memory_util_pct":int(util.memory)}


class _Nvml:
    def __init__(self):
        self.pid=os.getpid()
        self.lib=F.CDLL("libnvidia-ml.so.1")
        self.handle=F.c_void_p()
        _check(self.lib.nvmlInit_v2())
        try:
            count=F.c_uint()
            _check(self.lib.nvmlDeviceGetCount_v2(F.byref(count)))
            if count.value!=1:
                raise ValueError("Single NVIDIA device required")
            _check(self.lib.nvmlDeviceGetHandleByIndex_v2(0,F.byref(self.handle)))
        except BaseException:
            self.close()
            raise
        atexit.register(self.close)

    def close(self):
        if self.pid==os.getpid():
            self.pid=None
            self.lib.nvmlShutdown()

    def device(self):
        m=_Memory(version=F.sizeof(_Memory)|(2<<24))
        u=_Utilization()
        _check(self.lib.nvmlDeviceGetMemoryInfo_v2(self.handle,F.byref(m)))
        _check(self.lib.nvmlDeviceGetUtilizationRates(self.handle,F.byref(u)))
        return _memory(m,u)

    def processes(self, wanted=None):
        # Never allocate an unbounded buffer from the driver's reported count.
        rows=(_Process*128)()
        count=F.c_uint(len(rows))
        _check(self.lib.nvmlDeviceGetComputeRunningProcesses_v3(self.handle,F.byref(count),rows))
        if count.value>len(rows):
            raise ValueError("Process observation overflow")
        return {row.pid:round(row.used/_MIB,1) for row in rows[:count.value]
                if (wanted is None or row.pid in wanted) and 0<row.pid and row.used!=2**64-1}


def _get():
    global _client,_last_failure
    if _client is None or _client.pid!=os.getpid():
        if _last_failure is not None and time.monotonic()-_last_failure<30:
            raise OSError("Telemetry temporarily unavailable")
        try:
            _client=_Nvml()
        except (OSError,AttributeError,ValueError):
            _last_failure=time.monotonic()
            raise
    return _client


def sample(pids=()):
    """Fresh sample, optionally restricted to specified engine process IDs."""
    with _LOCK:
        try:
            client=_get()
            result=client.device()
            if pids:
                result["process_mib"]=client.processes(pids)
            return result
        except (OSError,AttributeError,ValueError):
            return None


def _category(pid):
    """Read bounded local process hints. Never publish command lines or PIDs."""
    try:
        with Path("/proc",str(pid),"cmdline").open("rb") as stream:
            parts = stream.read(4096).lower().split(b"\0")
    except OSError:
        return "other"
    exe = parts[0].rsplit(b"/",1)[-1]
    if exe == b"llama-server":
        return "llm"
    if exe == b"starlight_tts_ggml":
        return "tts"
    if b"python" in parts[0]:
        if any(s.endswith((b"/lite_server.py",b"/gsv_server.py")) for s in parts[:5]):
            return "tts"
        if any(s.startswith((b"asr_service.",b"starlight_asr.",b"engines.asr_service.")) for s in parts[:5]):
            return "asr"
    return "other"


def resource_sample():
    """One sampling cycle for the voice monitor and all attached dashboards."""
    with _LOCK:
        try:
            client = _get()
            result = client.device()
        except (OSError,AttributeError,ValueError):
            return None
        try:
            processes = client.processes()
        except (OSError,AttributeError,ValueError):
            processes = None
    result["source"] = "nvml"
    # Process accounting may be unavailable to this user or change during
    # the two driver calls. Never replace the aggregate with a sum of PIDs.
    if processes is not None:
        parts = dict.fromkeys(("llm","asr","tts","other"),0)
        for pid,mib in processes.items():
            parts[_category(pid)] += mib
        measured = [(kind,round(mib)) for kind,mib in parts.items() if mib>=0.5]
        if sum(mib for _,mib in measured) <= result["used_mib"] + 2:
            result["parts"] = measured
    return result


def own_process():
    """Bound queries on health polling and expose the age of the actual sample."""
    global _cached_process
    with _LOCK:
        pid=os.getpid()
        now=time.monotonic()
        if _cached_process is None or _cached_process[0]!=pid or not 0<=now-_cached_process[1]<1.0:
            try:
                value=_get().processes({pid}).get(pid)
            except (OSError,ValueError,AttributeError):
                value=None
            _cached_process=pid,now,value
        _,at,value=_cached_process
        return {"process_mib":value,"process_source":"nvml" if value is not None else "unavailable",
                "process_age_s":round(now-at,3) if value is not None else None}
