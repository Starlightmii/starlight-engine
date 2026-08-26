"""Threat Board for TUI v3 (v3.24, wave-3 #6).

A panel listing the actual processes eating CPU/GPU right now — name,
PID, mem, GPU MiB, conda/env provenance — keyboard-selectable, `k` to
kill (with confirm). Shows *who* is burning the suit's power, not just
aggregate vitals.

CPU/mem from /proc/*/stat + status (pure stdlib, 2Hz refresh); GPU
attribution via `nvidia-smi --query-compute-apps` subprocess. Env
provenance by reading /proc/<pid>/environ for CONDA_DEFAULT_ENV.
Best-effort everywhere — a vanished PID or dead nvidia-smi never raises.
"""
import os
import subprocess
import time

__all__ = ["ThreatBoard"]

_CLK_TCK = os.sysconf("SC_CLK_TCK")


def _read_proc(pid):
    """Return (comm, cpu_seconds, rss_kb) for a pid, or None if gone."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            raw = f.read()
        # comm may contain spaces/parens — split around the last ')'
        lp, rp = raw.index("("), raw.rindex(")")
        comm = raw[lp + 1:rp]
        fields = raw[rp + 2:].split()
        utime = int(fields[11])
        stime = int(fields[12])
        cpu_s = (utime + stime) / _CLK_TCK
        with open(f"/proc/{pid}/status") as f:
            rss_kb = 0
            for ln in f:
                if ln.startswith("VmRSS:"):
                    rss_kb = int(ln.split()[1])
                    break
        return comm, cpu_s, rss_kb
    except Exception:
        return None


def _env_provenance(pid):
    """conda env / container hint from /proc/<pid>/environ."""
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            env = f.read().split(b"\0")
        for kv in env:
            if kv.startswith(b"CONDA_DEFAULT_ENV="):
                return kv.split(b"=", 1)[1].decode("utf-8", "replace")
        # container hint via cgroup
        with open(f"/proc/{pid}/cgroup") as f:
            cg = f.read()
        if "docker" in cg or "containerd" in cg:
            return "container"
    except Exception:
        pass
    return ""


class ThreatBoard:
    def __init__(self, top_n=10, refresh=2.0):
        self.top_n = top_n
        self.refresh = refresh
        self._last = 0.0
        self._procs = []          # list of dicts, sorted by cpu desc
        self._gpu = {}            # pid → MiB
        self.selected = 0

    # ── refresh ─────────────────────────────────────────────────────────
    def maybe_refresh(self):
        now = time.monotonic()
        if now - self._last < self.refresh:
            return
        self._last = now
        self._refresh_gpu()
        self._refresh_procs()

    def _refresh_gpu(self):
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-compute-apps=pid,used_memory",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=2).stdout
            gpu = {}
            for ln in out.strip().splitlines():
                parts = [p.strip() for p in ln.split(",")]
                if len(parts) >= 2 and parts[0].isdigit():
                    gpu[int(parts[0])] = int(float(parts[1]))
            self._gpu = gpu
        except Exception:
            pass   # keep last known

    def _refresh_procs(self):
        rows = []
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            pid = int(entry)
            info = _read_proc(pid)
            if info is None:
                continue
            comm, cpu_s, rss_kb = info
            rows.append({
                "pid": pid,
                "comm": comm[:18],
                "cpu_s": cpu_s,
                "rss_mb": rss_kb / 1024.0,
                "gpu_mb": self._gpu.get(pid, 0),
                "env": _env_provenance(pid),
            })
        # rank by GPU first (the suit's power), then CPU time
        rows.sort(key=lambda r: (r["gpu_mb"], r["cpu_s"]), reverse=True)
        self._procs = rows[:self.top_n]
        self.selected = min(self.selected, max(0, len(self._procs) - 1))

    # ── readouts ────────────────────────────────────────────────────────
    @property
    def procs(self):
        return self._procs

    def move(self, delta):
        if self._procs:
            self.selected = max(0, min(len(self._procs) - 1, self.selected + delta))

    def selected_proc(self):
        if 0 <= self.selected < len(self._procs):
            return self._procs[self.selected]
        return None

    def kill_selected(self, sig=None):
        """SIGTERM (default) the selected process. Returns (ok, msg)."""
        import signal as _sig
        p = self.selected_proc()
        if p is None:
            return False, "nothing selected"
        try:
            os.kill(p["pid"], sig or _sig.SIGTERM)
            return True, f"sent SIGTERM → {p['comm']} ({p['pid']})"
        except ProcessLookupError:
            return False, f"{p['comm']} already gone"
        except PermissionError:
            return False, f"no permission to kill {p['comm']}"
        except Exception as e:
            return False, str(e)

    # ── render ──────────────────────────────────────────────────────────
    def lines(self):
        """Render the board as text lines (caller wraps in a panel)."""
        if not self._procs:
            return ["  (no processes — refreshing…)"]
        out = [f"  {'PID':>7}  {'NAME':<18} {'GPU':>6} {'MEM':>7} {'ENV':<10}"]
        for i, p in enumerate(self._procs):
            mark = "▸" if i == self.selected else " "
            gpu = f"{p['gpu_mb']:>4}M" if p["gpu_mb"] else "   —"
            mem = f"{p['rss_mb']:>5.0f}M"
            env = p["env"][:10] or ""
            out.append(f"{mark}{p['pid']:>7}  {p['comm']:<18} {gpu:>6} {mem:>7} {env:<10}")
        return out
