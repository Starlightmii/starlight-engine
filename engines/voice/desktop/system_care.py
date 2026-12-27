"""CPU-only system diagnostics and conservative temporary-file cleanup.

``system_deep_scan`` collects bounded telemetry from psutil and local CLI
tools (``nvidia-smi``, ``journalctl``, ``paccache``, ``sensors``) and returns
both structured data and a compact markdown report.  Missing binaries or
permission errors are reported as errors instead of guessed values.

``clean_temp`` is a dry-run preview by default.  Actual deletion requires
``dry_run=False`` *and* ``approved=True``, only touches allowlisted Starlight
data directories, skips symlinks/``.gitkeep``/fresh files, and refuses known
dangerous cleanup scopes (pacman package cache wipes, ``/tmp``, ``~/.cache``,
runtime sockets, model caches).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[3]
DATA_ROOT = ROOT / "data"
CACHE_MAX_AGE = 24 * 3600
LOG_MAX_AGE = 7 * 24 * 3600
AUDIO_MAX_AGE = 24 * 3600
MAX_FILES_PER_TARGET = 5000
MAX_REPORT_CHARS = 6000

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]")
_SIZE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*([KMGTPE]?)(?:i?B)?\b", re.I)
_SCAN_LOCK = threading.Lock()

# Categories are fixed aliases to allowlisted directories with age thresholds.
ALLOWLIST = {
    "starlight-logs": ("logs", LOG_MAX_AGE),
    "starlight-cache": ("cache", CACHE_MAX_AGE),
    "starlight-audio-cache": ("audio_cache", AUDIO_MAX_AGE),
}
TARGET_ALIASES = {
    "logs": "starlight-logs",
    "starlight-logs": "starlight-logs",
    "cache": "starlight-cache",
    "starlight-cache": "starlight-cache",
    "audio_cache": "starlight-audio-cache",
    "starlight-audio-cache": "starlight-audio-cache",
}

# Explicit refusal vocabulary.  These are never deleted by system_care.
HARD_BLOCKERS = (
    "pacman -scc", "pacman -scc", "pacman -sc", "/tmp/", "/tmp",
    "~/.cache", "/home/*/.cache", "/run/", "/run", "run/user",
    ".sock", "socket", "huggingface", "hf_hub", "onnx",
    "torch", "pytorch", "shader", "mesa", "nvidia", "pip cache",
    "npm cache", "yarn cache", "uv cache", "docker", "podman",
)
BLOCKER_DETAILS = {
    "pacman -scc": "Refusing to wipe the pacman package cache; it may remove packages needed for offline recovery.",
    "/tmp": "Refusing to clear shared /tmp; other processes and sessions may own files there.",
    "~/.cache": "Refusing to clear the user's general cache directory; model and tool caches live there.",
    "/run": "Refusing to touch /run or runtime sockets.",
    "model caches": "Refusing to delete HuggingFace, ONNX, PyTorch/torch, shader, Mesa or NVIDIA caches.",
}


def _sanitize(text, limit=400):
    value = str(text if text is not None else "")
    value = _ANSI.sub("", value)
    value = _CONTROL.sub(" ", value)
    value = " ".join(value.replace("\r", "\n").split())
    if len(value) > limit:
        value = value[: max(0, limit - 1)].rstrip() + "…"
    return value


def _receipt(status, verified, data=None, *, message=None, error=None, **extra):
    out = {
        "status": status,
        "verified": bool(verified),
        "data": data if isinstance(data, dict) else {},
    }
    if error is not None:
        out["error"] = _sanitize(error, 400)
    if message is not None:
        out["message"] = _sanitize(message, 500)
    for key, value in extra.items():
        if key not in out:
            out[key] = value
    if out["status"] == "error" and not out.get("error"):
        out["error"] = out.get("message") or "System care operation failed."
    return out


def parse_size_bytes(text):
    """Parse a human size string such as ``23.2M`` into bytes, or None."""
    match = _SIZE.search(str(text or ""))
    if not match:
        return None
    number = float(match.group(1))
    if not math.isfinite(number):
        return None
    unit = match.group(2).upper()
    scale = {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3,
             "T": 1024 ** 4, "P": 1024 ** 5, "E": 1024 ** 6}[unit]
    return int(round(number * scale))


def _run(argv, timeout=4.0):
    try:
        return subprocess.run(list(argv), capture_output=True, text=True,
                              timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise RuntimeError(f"{argv[0]} is not installed") from exc
    except PermissionError as exc:
        raise RuntimeError(f"Permission denied running {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{argv[0]} timed out after {timeout:g}s") from exc
    except OSError as exc:
        raise RuntimeError(f"Could not run {argv[0]}: {exc}") from exc


def parse_journal_usage(text):
    raw = str(text or "").strip()
    match = re.search(r"take up\s+([0-9]+(?:\.[0-9]+)?\s*[KMGTPE]?(?:i?B)?)",
                      raw, re.I)
    if match and parse_size_bytes(match.group(1)) is not None:
        return parse_size_bytes(match.group(1))
    # Older journalctl versions print "Archived and active journals take up 0B".
    if "0B" in raw or "0 B" in raw:
        return 0
    return None


def parse_sensors_json(text):
    raw = str(text or "").strip()
    if not raw:
        return {"available": False, "error": "sensors produced no output", "readings": []}
    try:
        payload = json.loads(raw)
    except ValueError:
        return {"available": False, "error": "sensors JSON could not be parsed", "readings": []}
    readings = []

    def walk(node, path=(), depth=0):
        if depth > 6 or len(readings) >= 40:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                if len(readings) >= 40:
                    return
                name = _sanitize(key, 60)
                if (name.endswith("_input") and isinstance(value, (int, float))
                        and "temp" in " ".join(path + (name,)).lower()):
                    readings.append({"sensor": _sanitize(" / ".join(path + (name,)), 100),
                                     "celsius": round(float(value), 1)})
                elif isinstance(value, dict):
                    walk(value, path + (name,), depth + 1)
        elif isinstance(node, list):
            for item in node[:16]:
                walk(item, path, depth + 1)

    walk(payload)
    hottest = max(readings, key=lambda r: r["celsius"], default=None)
    return {"available": bool(readings), "readings": readings[:20], "hottest": hottest,
            **({"error": "no temperature readings found"} if not readings else {})}


def _probe_cpu():
    import psutil
    percent = psutil.cpu_percent(interval=0.15)
    count = psutil.cpu_count(logical=True)
    freq = psutil.cpu_freq()
    return {
        "available": True,
        "percent": round(float(percent), 1),
        "logical_cpus": count,
        "frequency_mhz": round(float(freq.current), 0) if freq else None,
    }


def _probe_memory():
    import psutil
    vm = psutil.virtual_memory()
    swap = psutil.swap_memory()
    return {
        "available": True,
        "percent": round(float(vm.percent), 1),
        "used_bytes": int(vm.used),
        "total_bytes": int(vm.total),
        "available_bytes": int(getattr(vm, "available", 0)),
        "swap_percent": round(float(swap.percent), 1),
    }


def _probe_disk():
    import psutil
    usage = psutil.disk_usage(str(Path.home()))
    return {
        "available": True,
        "path": "/",
        "percent": round(float(usage.percent), 1),
        "used_bytes": int(usage.used),
        "total_bytes": int(usage.total),
        "free_bytes": int(usage.free),
    }


def _probe_gpu():
    if not shutil.which("nvidia-smi"):
        return {"available": False, "error": "nvidia-smi is not installed", "gpus": []}
    try:
        proc = _run([
            "nvidia-smi",
            "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
            "--format=csv,noheader,nounits",
        ], timeout=4.0)
    except RuntimeError as exc:
        return {"available": False, "error": str(exc), "gpus": []}
    if proc.returncode != 0:
        return {"available": False,
                "error": _sanitize((proc.stderr or proc.stdout or "nvidia-smi failed")[:200]),
                "gpus": []}
    gpus = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        fields = [part.strip() for part in line.split(",")]
        if len(fields) < 5:
            continue

        def number(raw):
            try:
                return float(raw)
            except ValueError:
                return None

        used = number(fields[2])
        total = number(fields[3])
        gpus.append({
            "name": _sanitize(fields[0], 80),
            "utilization_percent": number(fields[1]),
            "memory_used_mib": used,
            "memory_total_mib": total,
            "memory_percent": (round(used / total * 100.0, 1)
                               if used is not None and total else None),
            "temperature_c": number(fields[4]),
        })
    if not gpus:
        return {"available": False, "error": "nvidia-smi returned no GPU rows", "gpus": []}
    return {"available": True, "gpus": gpus[:8]}


def _probe_logs():
    result = {"available": False, "journal_bytes": None, "pacman_candidates": None,
              "notes": []}
    if shutil.which("journalctl"):
        try:
            proc = _run(["journalctl", "--disk-usage"], timeout=3.0)
            if proc.returncode == 0:
                size = parse_journal_usage(proc.stdout)
                result["journal_bytes"] = size
                result["available"] = size is not None
                if size is None:
                    result["notes"].append("journalctl disk usage was not parseable")
            else:
                result["notes"].append(_sanitize(proc.stderr or "journalctl failed", 120))
        except RuntimeError as exc:
            result["notes"].append(str(exc))
    else:
        result["notes"].append("journalctl is not installed")
    if shutil.which("paccache"):
        try:
            proc = _run(["paccache", "-dk2"], timeout=4.0)
            if proc.returncode == 0:
                output = proc.stdout or ""
                if "no candidate packages found" in output.lower():
                    result["pacman_candidates"] = 0
                else:
                    lines = [line for line in output.splitlines()
                             if line.strip() and not line.strip().startswith("==>")]
                    result["pacman_candidates"] = len(lines)
                result["available"] = True
            else:
                result["notes"].append(_sanitize(proc.stderr or "paccache failed", 120))
        except RuntimeError as exc:
            result["notes"].append(str(exc))
    else:
        result["notes"].append("paccache is not available")
    return result


def _probe_sensors():
    if not shutil.which("sensors"):
        return {"available": False, "error": "sensors is not installed", "readings": []}
    try:
        proc = _run(["sensors", "-j"], timeout=4.0)
    except RuntimeError as exc:
        return {"available": False, "error": str(exc), "readings": []}
    if proc.returncode != 0:
        return {"available": False,
                "error": _sanitize((proc.stderr or proc.stdout or "sensors failed")[:160]),
                "readings": []}
    return parse_sensors_json(proc.stdout)


_SCOPE_PROBES = {
    "quick": ("cpu", "memory", "disk", "gpu"),
    "full": ("cpu", "memory", "disk", "gpu", "logs", "sensors"),
    "cpu": ("cpu",),
    "memory": ("memory",),
    "disk": ("disk",),
    "gpu": ("gpu",),
    "logs": ("logs",),
}
_PROBES = {
    "cpu": _probe_cpu, "memory": _probe_memory, "disk": _probe_disk,
    "gpu": _probe_gpu, "logs": _probe_logs, "sensors": _probe_sensors,
}


def _human_bytes(value):
    if value is None:
        return "unknown"
    amount = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if amount < 1024 or unit == "TiB":
            return f"{amount:.1f} {unit}" if unit != "B" else f"{int(amount)} B"
        amount /= 1024.0
    return f"{value} B"


def build_report(scope, probes, scanned_at):
    lines = [f"# Starlight system care scan ({scope})",
             "", f"Scanned at {_sanitize(scanned_at, 40)}", ""]
    if "cpu" in probes:
        item = probes["cpu"]
        if item.get("available"):
            lines.append(f"- CPU: {item['percent']}% ({item.get('logical_cpus')} logical CPUs)")
        else:
            lines.append(f"- CPU: unavailable ({_sanitize(item.get('error', 'probe failed'), 100)})")
    if "memory" in probes:
        item = probes["memory"]
        if item.get("available"):
            lines.append(f"- Memory: {item['percent']}% used "
                         f"({_human_bytes(item.get('used_bytes'))} / {_human_bytes(item.get('total_bytes'))})")
        else:
            lines.append(f"- Memory: unavailable ({_sanitize(item.get('error', 'probe failed'), 100)})")
    if "disk" in probes:
        item = probes["disk"]
        if item.get("available"):
            lines.append(f"- Disk: {item['percent']}% used, {_human_bytes(item.get('free_bytes'))} free")
        else:
            lines.append(f"- Disk: unavailable ({_sanitize(item.get('error', 'probe failed'), 100)})")
    if "gpu" in probes:
        item = probes["gpu"]
        if item.get("available"):
            for gpu in item.get("gpus", []):
                mem = gpu.get("memory_percent")
                lines.append(f"- GPU: {gpu['name']} util {gpu.get('utilization_percent')}%"
                             + (f", VRAM {mem}%" if mem is not None else "")
                             + (f", {gpu.get('temperature_c')} C" if gpu.get("temperature_c") is not None else ""))
        else:
            lines.append(f"- GPU: unavailable ({_sanitize(item.get('error', 'probe failed'), 100)})")
    if "logs" in probes:
        item = probes["logs"]
        if item.get("journal_bytes") is not None:
            lines.append(f"- Journal: {_human_bytes(item['journal_bytes'])} on disk")
        if item.get("pacman_candidates") is not None:
            lines.append(f"- Pacman cache candidates (dry-run): {item['pacman_candidates']}")
        for note in item.get("notes", []):
            lines.append(f"- Logs note: {_sanitize(note, 120)}")
    if "sensors" in probes:
        item = probes["sensors"]
        if item.get("hottest"):
            hot = item["hottest"]
            lines.append(f"- Sensors: hottest {hot['sensor']} at {hot['celsius']} C")
        elif item.get("error"):
            lines.append(f"- Sensors: unavailable ({_sanitize(item['error'], 100)})")
    report = "\n".join(lines)
    if len(report) > MAX_REPORT_CHARS:
        report = report[: MAX_REPORT_CHARS - 1] + "…"
    return report


def _push_scan_to_canvas(scope, report):
    """POST the Markdown scan report to the local Starlight Canvas."""
    try:
        from canvas import handoff
        receipt = handoff.push_markdown(
            f"Starlight system care scan ({scope})", report,
            timeout=handoff.CANVAS_TIMEOUT,
            url=handoff.CANVAS_RENDER_URL,
            urlopen=urllib.request.urlopen)
    except Exception as exc:
        return {"status": "error", "verified": False, "error": type(exc).__name__}
    if not isinstance(receipt, dict):
        return {"status": "error", "verified": False,
                "error": "Canvas returned an invalid receipt."}
    result = {
        "status": receipt.get("status", "error"),
        "verified": bool(receipt.get("verified")),
    }
    for key in ("id", "title", "kind", "doc_url", "report_url", "report_name",
                "report_path"):
        if receipt.get(key) is not None:
            result[key] = receipt[key]
    if receipt.get("error"):
        result["error"] = _sanitize(receipt["error"], 160)
    return result


def system_deep_scan(scope="quick", *, show_in_canvas=False, push_to_canvas=True):
    """Run bounded parallel probes for *scope* and return a receipt.

    The full Markdown report is automatically handed to the local Starlight
    Canvas through the loopback control API (``push_to_canvas=False`` is only
    for a caller such as the combined briefing that pushes its own report).
    ``show_in_canvas`` is retained for compatibility and no longer required.
    """
    if not isinstance(scope, str) or scope not in _SCOPE_PROBES:
        return _receipt("error", False, {"scope": _sanitize(scope, 40)},
                        error="Unknown scan scope; use quick, full, cpu, memory, disk, gpu or logs.")
    names = _SCOPE_PROBES[scope]
    probes = {}
    with ThreadPoolExecutor(max_workers=min(4, len(names))) as pool:
        futures = {name: pool.submit(_PROBES[name]) for name in names}
        for name, future in futures.items():
            try:
                value = future.result(timeout=6.0)
                if not isinstance(value, dict):
                    value = {"available": False, "error": "probe returned no data"}
            except FutureTimeout:
                value = {"available": False, "error": f"{name} probe timed out"}
            except Exception as exc:
                value = {"available": False,
                         "error": f"{type(exc).__name__}: {_sanitize(str(exc), 120)}"}
            probes[name] = value
    scanned_at = datetime.now().astimezone().isoformat(timespec="seconds")
    report = build_report(scope, probes, scanned_at)
    summaries = []
    if probes.get("cpu", {}).get("available"):
        summaries.append(f"CPU {probes['cpu']['percent']}%")
    if probes.get("memory", {}).get("available"):
        summaries.append(f"memory {probes['memory']['percent']}%")
    if probes.get("disk", {}).get("available"):
        summaries.append(f"disk {probes['disk']['percent']}%")
    if probes.get("gpu", {}).get("available"):
        gpu = probes["gpu"]["gpus"][0]
        summaries.append(f"GPU {gpu.get('utilization_percent')}%")
    if probes.get("logs", {}).get("journal_bytes") is not None:
        summaries.append(f"journal {_human_bytes(probes['logs']['journal_bytes'])}")
    if probes.get("sensors", {}).get("hottest"):
        hot = probes["sensors"]["hottest"]
        summaries.append(f"hottest sensor {hot['celsius']} C")
    any_available = any(item.get("available") for item in probes.values())
    data = {"scope": scope, "scanned_at": scanned_at, "probes": probes,
            "report_markdown": report}
    if not any_available:
        errors = [item.get("error") for item in probes.values() if item.get("error")]
        return _receipt("error", False, data,
                        error="No scan probe succeeded: " + "; ".join(_sanitize(e, 100) for e in errors[:4]),
                        message="System scan could not read any telemetry.")
    spoken = "System scan: " + (", ".join(summaries) if summaries else "partial telemetry available") + "."
    spoken_summary = spoken
    if push_to_canvas:
        from control_state import locked_on_disk
        if locked_on_disk():
            canvas = {"status": "skipped", "verified": False,
                      "error": "Assistant locked."}
        else:
            canvas = _push_scan_to_canvas(scope, report)
        data["canvas"] = canvas
        if canvas.get("verified"):
            spoken_summary = spoken + " The full report is open in the Starlight Canvas."
        else:
            spoken_summary = spoken + " I could not open the full report in the Canvas."
    return _receipt("completed", True, data, message=spoken_summary,
                    spoken_summary=spoken_summary)


# ── cleanup with strict allowlist ──────────────────────────────
def classify_blocker(target):
    """Return a refusal reason if *target* matches a hard-blocked scope."""
    text = str(target or "").strip().lower()
    if not text:
        return "Empty cleanup target."
    if "pacman" in text and ("-scc" in text or "-sc" in text
                             or "cache" in text or "clean" in text):
        return BLOCKER_DETAILS["pacman -scc"]
    if text.startswith("/tmp") or " /tmp" in text or "tmp/" in text:
        return BLOCKER_DETAILS["/tmp"]
    if ".cache" in text and "starlight" not in text:
        return BLOCKER_DETAILS["~/.cache"]
    if text.startswith("/run") or "/run/" in text or "run/user" in text:
        return BLOCKER_DETAILS["/run"]
    if ".sock" in text or "socket" in text:
        return BLOCKER_DETAILS["/run"]
    if (text.startswith("~") or text.startswith("/home")) and ".cache" in text:
        return BLOCKER_DETAILS["~/.cache"]
    forbidden_tokens = ("huggingface", "hf_hub", "onnx", "torch", "pytorch",
                        "shader", "mesa", "nvidia", "pip cache", "npm cache",
                        "yarn cache", "uv cache", "docker", "podman")
    if any(token in text for token in forbidden_tokens):
        return BLOCKER_DETAILS["model caches"]
    return None


def _resolve_targets(targets):
    """Map requested targets to allowlisted directories + age thresholds."""
    if targets is None:
        names = ["starlight-logs", "starlight-cache", "starlight-audio-cache"]
    elif isinstance(targets, str):
        names = [targets]
    elif isinstance(targets, (list, tuple)):
        names = list(targets)
    else:
        raise ValueError("Targets must be a list of allowlisted category names.")
    selected = {}
    for raw in names:
        if not isinstance(raw, str):
            raise ValueError("Each cleanup target must be a string.")
        value = raw.strip()
        if not value:
            continue
        alias = TARGET_ALIASES.get(value.lower())
        if alias is not None:
            selected[alias] = True
            continue
        # Accept an absolute path only when it resolves inside an allowlisted
        # directory. Check this before the generic /tmp blocker so a test or
        # relocated DATA_ROOT living under /tmp still addresses its own data.
        if value.startswith("/") or value.startswith("~"):
            candidate = Path(value).expanduser()
            resolved = candidate.resolve(strict=False)
            matched = False
            for category, (subdir, _age) in ALLOWLIST.items():
                allowed = (DATA_ROOT / subdir).resolve(strict=False)
                if resolved == allowed or allowed in resolved.parents:
                    selected[category] = True
                    matched = True
                    break
            if matched:
                continue
            blocker = classify_blocker(value)
            if blocker:
                raise PermissionError(blocker)
            raise PermissionError("Cleanup target is outside the Starlight data allowlist.")
        blocker = classify_blocker(value)
        if blocker:
            raise PermissionError(blocker)
        raise ValueError(f"Unknown cleanup target '{_sanitize(value, 60)}'.")
    if not selected:
        raise ValueError("No cleanup targets selected.")
    return selected


def _collect_files(targets, now=None):
    now_ts = time.time() if now is None else float(now)
    selected = _resolve_targets(targets)
    categories = []
    total_bytes = 0
    total_files = 0
    for category, (_flag, max_age) in ALLOWLIST.items():
        if category not in selected:
            continue
        subdir, age = ALLOWLIST[category]
        base = DATA_ROOT / subdir
        entry = {"category": category, "path": str(base), "max_age_seconds": age,
                 "exists": base.is_dir(), "files": [], "bytes": 0, "eligible": False}
        if base.is_dir() and not base.is_symlink():
            base_resolved = base.resolve(strict=False)
            count = 0
            try:
                walker = os.walk(base_resolved, followlinks=False)
                for directory, dirnames, filenames in walker:
                    dirnames[:] = [d for d in dirnames[:64]
                                   if not (Path(directory) / d).is_symlink()]
                    for filename in sorted(filenames)[:64]:
                        if count >= MAX_FILES_PER_TARGET:
                            break
                        path = Path(directory) / filename
                        if filename == ".gitkeep" or path.is_symlink() or not path.is_file():
                            continue
                        try:
                            info = path.lstat()
                        except OSError:
                            continue
                        if (now_ts - info.st_mtime) < age:
                            continue
                        resolved = path.resolve(strict=False)
                        if base_resolved not in resolved.parents:
                            continue
                        entry["files"].append({"path": str(path), "bytes": int(info.st_size)})
                        entry["bytes"] += int(info.st_size)
                        count += 1
                    if count >= MAX_FILES_PER_TARGET:
                        break
            except OSError as exc:
                entry["error"] = _sanitize(str(exc), 160)
        entry["eligible"] = bool(entry["files"])
        # Keep receipts bounded: report all aggregated bytes plus a capped list.
        entry["file_count"] = len(entry["files"])
        entry["examples"] = [f["path"] for f in entry["files"][:5]]
        entry.pop("files", None)
        categories.append(entry)
        total_bytes += entry["bytes"]
        total_files += entry["file_count"]
    return categories, total_files, total_bytes


def clean_temp(dry_run=True, targets=None, approved=False, now=None):
    """Preview or delete old files in allowlisted Starlight data directories.

    Dry-run is the default.  A destructive call requires both
    ``dry_run=False`` and ``approved=True`` (the caller supplies approval only
    after the owner/access gate has approved the action).
    """
    try:
        preview = _collect_files(targets, now=now)
    except PermissionError as exc:
        return _receipt("error", False, {"blocked": True, "dry_run": bool(dry_run)},
                        error=str(exc))
    except ValueError as exc:
        return _receipt("error", False, {"dry_run": bool(dry_run)}, error=str(exc))
    categories, file_count, total_bytes = preview
    base_data = {"dry_run": bool(dry_run), "categories": categories,
                 "file_count": file_count, "total_bytes": total_bytes,
                 "total_human": _human_bytes(total_bytes)}
    if dry_run:
        return _receipt("completed", True,
                        {**base_data, "deleted": False, "requires_confirmation": True},
                        message=(f"Dry run: {file_count} old file(s), {_human_bytes(total_bytes)}, "
                                 "would be freed. Nothing was deleted."))
    if approved is not True:
        return _receipt("error", False,
                        {**base_data, "deleted": False, "approval_required": True},
                        error="Actual cleanup requires explicit owner approval; run a dry run first.")
    # Re-collect file paths for deletion (the preview dropped them to stay bounded).
    selected = _resolve_targets(targets)
    now_ts = time.time() if now is None else float(now)
    deleted = []
    failed = []
    freed_bytes = 0
    for category, (subdir, _flag_age) in ALLOWLIST.items():
        if category not in selected:
            continue
        _sub, age = ALLOWLIST[category]
        base = DATA_ROOT / subdir
        if not base.is_dir() or base.is_symlink():
            continue
        base_resolved = base.resolve(strict=False)
        candidates = []
        try:
            for directory, dirnames, filenames in os.walk(base_resolved, followlinks=False):
                dirnames[:] = [d for d in dirnames[:64]
                               if not (Path(directory) / d).is_symlink()]
                for filename in sorted(filenames)[:64]:
                    if len(candidates) >= MAX_FILES_PER_TARGET:
                        break
                    path = Path(directory) / filename
                    if filename == ".gitkeep" or path.is_symlink() or not path.is_file():
                        continue
                    try:
                        info = path.lstat()
                    except OSError:
                        continue
                    if (now_ts - info.st_mtime) < age:
                        continue
                    resolved = path.resolve(strict=False)
                    if base_resolved not in resolved.parents:
                        continue
                    candidates.append((path, int(info.st_size)))
                if len(candidates) >= MAX_FILES_PER_TARGET:
                    break
        except OSError as exc:
            failed.append({"path": str(base), "error": _sanitize(str(exc), 120)})
            continue
        for path, size in candidates:
            try:
                path.unlink()
                deleted.append({"path": str(path), "bytes": size})
                freed_bytes += size
            except OSError as exc:
                failed.append({"path": str(path), "error": _sanitize(str(exc), 120)})
    # Verify: no eligible old files remain (ignoring ones that failed due to perms).
    remaining = 0
    for category in selected:
        subdir, age = ALLOWLIST[category]
        base = DATA_ROOT / subdir
        if not base.is_dir() or base.is_symlink():
            continue
        try:
            for directory, dirnames, filenames in os.walk(base, followlinks=False):
                dirnames[:] = [d for d in dirnames[:32]
                               if not (Path(directory) / d).is_symlink()]
                for filename in filenames[:64]:
                    path = Path(directory) / filename
                    if filename == ".gitkeep" or path.is_symlink() or not path.is_file():
                        continue
                    try:
                        info = path.lstat()
                    except OSError:
                        continue
                    if (now_ts - info.st_mtime) >= age:
                        remaining += 1
        except OSError:
            pass
    verified = not failed and remaining == 0
    data = {**base_data, "deleted": True, "deleted_files": len(deleted),
            "deleted_bytes": freed_bytes, "deleted_human": _human_bytes(freed_bytes),
            "deleted_examples": [d["path"] for d in deleted[:10]],
            "failed": failed[:10], "failed_count": len(failed),
            "remaining_old_files": remaining, "approved": True}
    if failed:
        return _receipt("error", verified, data,
                        error=f"Cleanup removed {len(deleted)} file(s) but {len(failed)} failed.",
                        message=f"Partially cleaned {_human_bytes(freed_bytes)}; see errors.")
    return _receipt("completed", verified, data,
                    message=f"Deleted {len(deleted)} old file(s) and freed {_human_bytes(freed_bytes)}.")


def dispatch(args, *, approved=False):
    """Execute one validated ``system_care`` tool call."""
    from control_state import locked_on_disk
    if locked_on_disk():
        return _receipt("skipped", False, {}, message="Assistant locked.")
    if not isinstance(args, dict):
        return _receipt("error", False, {}, error="system_care expects an argument object.")
    action = args.get("action")
    try:
        if action == "scan":
            return system_deep_scan(
                args.get("scope") or "quick",
                show_in_canvas=(args.get("show_in_canvas") is True))
        if action == "clean":
            confirm = args.get("confirm") is True
            return clean_temp(dry_run=not confirm, targets=args.get("targets"),
                              approved=(approved is True))
        return _receipt("error", False, {"action": _sanitize(action, 40)},
                        error="Unsupported system_care action.")
    except Exception as exc:
        return _receipt("error", False, {"action": _sanitize(action, 40)},
                        error=f"{type(exc).__name__}: {exc}")
