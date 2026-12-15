"""Fail-closed admission for optional project repair and evaluation work.

This is a conservative Linux host-memory gate, not an allocation guarantee.
It never changes process limits, frees caches, terminates processes or swaps models.
"""
from pathlib import Path
import math

MIN_AVAILABLE_MIB=1536
MAX_FULL_PSI=5.0

def sample():
    try:
        values={}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key,_,value=line.partition(":")
            if key in ("MemAvailable","SwapTotal","SwapFree"):
                values[key]=int(value.split()[0])//1024
        full=next(line for line in Path("/proc/pressure/memory").read_text().splitlines() if line.startswith("full "))
        psi=float(next(field.split("=",1)[1] for field in full.split()[1:] if field.startswith("avg10=")))
        available=values["MemAvailable"]
        swap_used=values["SwapTotal"]-values["SwapFree"]
        if min(available,swap_used)<0 or not math.isfinite(psi) or not 0<=psi<=100:raise ValueError("Invalid memory sample")
        return {"available_mib":available,"swap_used_mib":swap_used,"full_psi_avg10":psi}
    except (OSError,ValueError,KeyError,IndexError,StopIteration):
        return None

def admission(s):
    if not isinstance(s,dict):return "memory_sample_unavailable"
    try:
        available=s["available_mib"];psi=s["full_psi_avg10"]
        if type(available) is not int or available<0 or type(psi) not in (float,int) or not math.isfinite(psi) or not 0<=psi<=100:
            return "memory_sample_unavailable"
        if available<MIN_AVAILABLE_MIB:return "low_available_ram"
        if psi>=MAX_FULL_PSI:return "memory_stall_pressure"
        return None
    except (KeyError,TypeError,ValueError):return "memory_sample_unavailable"

def check():
    observed=sample()
    return {"admitted":admission(observed) is None,"reason":admission(observed),"sample":observed,
            "minimum_available_mib":MIN_AVAILABLE_MIB,"maximum_full_psi_avg10":MAX_FULL_PSI}
