#!/usr/bin/env python3
"""Read-only hardware capability and local workflow report for Starlight Engine."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import statistics
import subprocess

MIB = 1024 * 1024
VENDORS = {"0x10de": "nvidia", "0x1002": "amd", "0x8086": "intel", "0x106b": "apple"}
BACKEND_DOC = "https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md"
CGROUP_DOC = "https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html"
REPORT_MAX_BYTES = 512 * 1024


def read_small(path: Path) -> str:
    try:
        with path.open(encoding="utf-8", errors="replace") as src:
            return src.read(64 * 1024).strip()
    except OSError:
        return ""


def number(s: str) -> int | None:
    try:
        value = int(s)
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def bytes_to_mib(n: int | None) -> int | None:
    return None if n is None else n // MIB


def linux_memory(proc: Path) -> dict:
    values = {}
    for line in read_small(proc / "meminfo").splitlines():
        key, _, tail = line.partition(":")
        if key in {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"}:
            cols = tail.split()
            if len(cols) == 2 and cols[1] == "kB":
                n = number(cols[0])
                if n is not None:
                    values[key] = n * 1024
    return values


def cgroup_limits(proc: Path, group_root: Path) -> dict:
    """Return visible v2 limits, including stricter ancestor limits."""
    row = next((s.removeprefix("0::") for s in read_small(proc / "self/cgroup").splitlines()
                if s.startswith("0::/")), "")
    path = PurePosixPath(row)
    if not row or ".." in path.parts or path.anchor != "/":
        return {}
    ram_limits, ram_headrooms, cpu_quotas = [], [], []
    group = group_root.joinpath(*path.parts[1:])
    # In some container layouts membership is namespaced and mount roots
    # need not match /proc/self/cgroup. Do not mistake a missing group for
    # the host's root or infer unlimited resources from missing counters.
    if not group.is_dir():
        return {}
    current = group
    while True:
        limit = number(read_small(current / "memory.max"))
        used = number(read_small(current / "memory.current"))
        if limit is not None:
            ram_limits.append(limit)
            if used is not None:
                ram_headrooms.append(max(0, limit - used))
        cpu = read_small(current / "cpu.max").split()
        if len(cpu) == 2:
            quota, period = map(number, cpu)
            if quota is not None and period and quota > 0:
                cpu_quotas.append(quota / period)
        if current == group_root:
            break
        current = current.parent
    return {
        "memory_limit": min(ram_limits) if ram_limits else None,
        "memory_headroom": min(ram_headrooms) if ram_headrooms else None,
        "cpu_quota": min(cpu_quotas) if cpu_quotas else None,
    }


def lower(*values):
    return min((v for v in values if v is not None), default=None)


def pci_key(value: str) -> str:
    match = re.fullmatch(r"([0-9a-f]+):([0-9a-f]{2}):([0-9a-f]{2})\.([0-7])",
                         value.strip(), re.IGNORECASE)
    if not match:
        return ""
    domain, bus, device, fn = match.groups()
    return f"{int(domain, 16):04x}:{bus.lower()}:{device.lower()}.{fn}"


def drm_devices(sys: Path) -> list[dict]:
    # PCI devices also capture GPUs running without a connected display.
    pci = sorted((sys / "bus/pci/devices").glob("*"))
    drm = [p / "device" for p in sorted((sys / "class/drm").glob("card*"))
           if re.fullmatch(r"card\d+", p.name) and (p / "device").is_dir()]
    out, seen = [], set()
    for node in [*pci, *drm]:
        try:
            key = node.resolve(strict=True)
        except OSError:
            continue
        is_display = read_small(node / "class").startswith("0x03") or node in drm
        if key in seen or not is_display:
            continue
        seen.add(key)
        vendor = VENDORS.get(read_small(node / "vendor"), "unknown")
        driver = (node / "driver").resolve().name if (node / "driver").is_symlink() else None
        if driver == "asahi":
            vendor = "apple"
        vram = number(read_small(node / "mem_info_vram_total"))
        used = number(read_small(node / "mem_info_vram_used"))
        out.append({
            "_pci": pci_key(key.name), "vendor": vendor, "driver": driver, "name": None,
            "vram_total_mib": bytes_to_mib(vram),
            "vram_available_mib": bytes_to_mib(max(0, vram - used))
                if vram is not None and used is not None else None,
            "detection": "kernel display device",
        })
    return out


def nvidia_metrics() -> str:
    # No shell and no project-local binary; driver errors/timeouts never block the report.
    cmd = shutil.which("nvidia-smi", path="/usr/bin:/usr/local/bin:/bin")
    if not cmd:
        return ""
    try:
        p = subprocess.run([cmd, "--query-gpu=pci.bus_id,name,memory.total,memory.free",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True,
                           errors="replace", timeout=2.0, check=False)
        return p.stdout if p.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def merge_nvidia(devices: list[dict], output: str) -> list[dict]:
    by_pci = {d["_pci"]: d for d in devices if d["_pci"]}
    for fields in csv.reader(output.splitlines(), skipinitialspace=True):
        if len(fields) != 4:
            continue
        bus, name, total, free = fields
        bus = pci_key(bus)
        if not bus:
            continue
        total, free = number(total), number(free)
        if total is not None and free is not None:
            free = min(total, free)
        row = by_pci.get(bus)
        if row is None:
            row = {"_pci": bus}
            devices.append(row)
            by_pci[bus] = row
        row.update(vendor="nvidia", driver=row.get("driver") or "nvidia-smi reachable",
                   name=name.strip()[:100], vram_total_mib=total, vram_available_mib=free,
                   detection="nvidia-smi")
    return [{k: v for k, v in d.items() if k != "_pci"} for d in devices]


def advice(report: dict) -> tuple[list[str], list[str]]:
    hints, flags = [], []
    linux = report["platform"]["system"] == "Linux"
    apple_mac = report["platform"]["system"] == "Darwin" and report["platform"]["arch"] in {"aarch64", "arm64"}
    if not linux:
        flags.append("Full Starlight desktop runtime was only exercised on Linux.")
    labels = {d["vendor"] for d in report["gpus"]}
    options = {"nvidia": "CUDA (verify the driver and llama.cpp build)",
               "amd": "Vulkan or ROCm/HIP (check the exact GPU in the vendor support matrix)",
               "intel": "Vulkan, SYCL or OpenVINO (verify this GPU and the selected build)",
               "apple": "Use CPU as the Linux baseline; verify GPU support for your kernel and build"}
    if apple_mac:
        hints.append("Apple Silicon: upstream llama.cpp supports Metal on macOS; this is not validation of Starlight's Linux-specific services.")
    for vendor, option in options.items():
        if vendor in labels:
            hints.append(f"{vendor.upper()}: {option}.")
    if not hints:
        hints.append("Use a CPU-only model as the baseline; a usable GPU backend was not established by this probe.")
    hints.append("Keep a stable model/context/voice during comparisons. Measure first and warm replies separately before changing model size or device offload.")
    free_disk = report["storage"]["free_mib"]
    if free_disk is not None and free_disk < 8192:
        flags.append("Less than 8 GiB free on the selected filesystem. Check exact artifact sizes before downloads, caches, or voice training.")
    memory = report["memory"]["available_mib"]
    if memory is not None and memory < 2048:
        flags.append("Less than 2 GiB usable RAM right now. Test a smaller model or shorter context before adding concurrent workloads.")
    vram = [g["vram_available_mib"] for g in report["gpus"] if g["vram_available_mib"] is not None]
    if vram and max(vram) < 2048:
        flags.append("No measured GPU has 2 GiB free VRAM right now. Avoid launching another GPU-heavy workload without checking its exact needs.")
    if report["cpu"]["budget"] is not None and report["cpu"]["budget"] < 2:
        flags.append("The current process can use fewer than two CPU cores by affinity/quota. Keep local inference and benchmarks serial.")
    return hints, flags


def snapshot(workspace: Path, *, proc=Path("/proc"), sys=Path("/sys"), os_name=None,
             arch=None, probe_nvidia=nvidia_metrics, disk_usage=shutil.disk_usage) -> dict:
    os_name = os_name or platform.system()
    arch = arch or platform.machine()
    host_cpu = os.cpu_count()
    try:
        affinity = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        affinity = None
    linux = os_name == "Linux"
    m = linux_memory(proc) if linux else {}
    groups = cgroup_limits(proc, sys / "fs/cgroup") if linux else {}
    physical_total = m.get("MemTotal")
    host_available = m.get("MemAvailable")
    disk = None
    try:
        disk = disk_usage(workspace)
    except OSError:
        pass
    report = {
        "schema": 1,
        "platform": {"system": os_name, "arch": arch, "linux_runtime_target": linux},
        "cpu": {"logical": host_cpu, "affinity": affinity, "v2_quota": groups.get("cpu_quota"),
                "budget": lower(host_cpu, affinity, groups.get("cpu_quota"))},
        "memory": {"total_mib": bytes_to_mib(physical_total),
                   "host_available_mib": bytes_to_mib(host_available),
                   "available_mib": bytes_to_mib(lower(host_available, groups.get("memory_headroom"))),
                   "v2_limit_mib": bytes_to_mib(groups.get("memory_limit")),
                   "swap_used_mib": bytes_to_mib(max(0, m["SwapTotal"] - m["SwapFree"]))
                       if "SwapTotal" in m and "SwapFree" in m else None},
        "storage": {"total_mib": bytes_to_mib(disk.total) if disk else None,
                    "free_mib": bytes_to_mib(disk.free) if disk else None},
        "gpus": merge_nvidia(drm_devices(sys), probe_nvidia()) if linux else [],
        "sources": {"llama_cpp_backends": BACKEND_DOC, "cgroup_v2": CGROUP_DOC},
    }
    report["recommendations"], report["warnings"] = advice(report)
    return report


def workflow_report(path: Path) -> dict:
    # Only inspect an explicitly supplied regular file; ignore all prompts/answers.
    if not path.is_file():
        raise ValueError("not a regular file")
    with path.open("rb") as f:
        raw = f.read(REPORT_MAX_BYTES + 1)
    if len(raw) > REPORT_MAX_BYTES:
        raise ValueError("report exceeds 512 KiB")
    data = json.loads(raw)
    cases = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(cases, list) or not cases or len(cases) > 2000:
        raise ValueError("missing or invalid cases list")
    if any(not isinstance(row, dict) or not isinstance(row.get("passed"), bool) for row in cases):
        raise ValueError("invalid case record")
    times = sorted(float(row["seconds"]) for row in cases if row["passed"]
                   and type(row.get("seconds")) in (int, float)
                   and 0 <= row["seconds"] < 86400)
    return {"file": path.name, "passed": sum(row["passed"] for row in cases), "total": len(cases),
            "timed_passes": len(times), "median_pass_seconds": round(statistics.median(times), 3) if times else None,
            "p95_pass_seconds": round(times[math.ceil(len(times) * .95) - 1], 3) if times else None}


def main(argv=None) -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--json", action="store_true", help="Print a versioned machine-readable report.")
    cli.add_argument("--workspace", type=Path, default=Path.cwd(), help="Filesystem to inspect (default: current directory).")
    cli.add_argument("--workflow-report", action="append", type=Path, default=[],
                     help="Read summary timings from an explicit Starlight evaluation JSON; repeat for comparisons.")
    args = cli.parse_args(argv)
    report = snapshot(args.workspace)
    reports = []
    for path in args.workflow_report:
        try:
            reports.append(workflow_report(path))
        except (OSError, ValueError) as exc:
            reports.append({"file": path.name, "error": str(exc) if isinstance(exc, ValueError) else type(exc).__name__})
    report["workflow_reports"] = reports
    if args.json:
        print(json.dumps(report, ensure_ascii=True, indent=2))
    else:
        def gib(mib):
            return "unknown" if mib is None else f"{mib / 1024:.2f} GiB"
        def display(value):
            return "".join(c if c.isprintable() else "?" for c in str(value))
        cpu = report["cpu"]
        mem = report["memory"]
        print(f"Starlight hardware doctor | {report['platform']['system']} {report['platform']['arch']}")
        print(f"CPU budget: {cpu['budget']} cores | RAM available: {gib(mem['available_mib'])} | disk free: {gib(report['storage']['free_mib'])}")
        for item in report["gpus"]:
            print(f"GPU: {display(item['name'] or item['vendor'])} ({display(item['driver'] or 'unknown driver')}); VRAM free: {gib(item['vram_available_mib'])}")
        if not report["gpus"]:
            print("GPU: no device verified by this OS probe")
        for line in report["warnings"]:
            print(f"Caution: {line}")
        for line in report["recommendations"]:
            print(f"Next: {line}")
        for row in reports:
            if "error" in row:
                print(f"Workflow report {display(row['file'])}: unavailable ({display(row['error'])})")
            else:
                print(f"Workflow {display(row['file'])}: {row['passed']}/{row['total']} passed; median {row['median_pass_seconds']} s, p95 {row['p95_pass_seconds']} s over {row['timed_passes']} timed passes.")
    return 1 if any("error" in row for row in reports) else 0


if __name__ == "__main__":
    raise SystemExit(main())
