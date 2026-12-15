"""Portable fixture tests for hardware doctor; never requires a live GPU."""
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/hardware_doctor.py"
spec = importlib.util.spec_from_file_location("hardware_doctor", SCRIPT)
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)


def sizedisk(free):
    return lambda _: shutil._ntuple_diskusage(100 * 1024 * d.MIB,
                                               (100 * 1024 - free) * d.MIB, free * d.MIB)


class HardwareDoctorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.proc = self.root / "proc"
        self.sys = self.root / "sys"

    def put(self, relative, value):
        p = self.root / relative
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(value, encoding="utf-8")
        return p

    def linux(self, nv="", disk=16384):
        return d.snapshot(self.root, proc=self.proc, sys=self.sys, os_name="Linux",
                          arch="x86_64", probe_nvidia=lambda: nv, disk_usage=sizedisk(disk))

    def pci(self, location, vendor, device_class="0x030000"):
        root = f"sys/bus/pci/devices/{location}"
        self.put(f"{root}/class", device_class)
        self.put(f"{root}/vendor", vendor)
        return root

    def test_v2_parent_limits_and_low_headroom(self):
        self.put("proc/meminfo", "MemTotal: 8388608 kB\nMemAvailable: 6291456 kB\nSwapTotal: 1024 kB\nSwapFree: 0 kB")
        self.put("proc/self/cgroup", "0::/slice/leaf")
        for suffix, value in {
            "slice/memory.max": 3 * 1024 * d.MIB,
            "slice/memory.current": 2560 * d.MIB,
            "slice/cpu.max": "150000 100000",
            "slice/leaf/memory.max": "max",
            "slice/leaf/cpu.max": "max 100000",
        }.items():
            self.put("sys/fs/cgroup/" + suffix, str(value))
        with patch.object(d.os, "cpu_count", return_value=12), \
             patch.object(d.os, "sched_getaffinity", return_value=set(range(4)), create=True):
            report = self.linux(disk=6000)
        self.assertEqual(report["cpu"], {"logical": 12, "affinity": 4, "v2_quota": 1.5, "budget": 1.5})
        self.assertEqual(report["memory"]["available_mib"], 512)
        self.assertEqual(report["memory"]["v2_limit_mib"], 3072)
        self.assertEqual(report["memory"]["swap_used_mib"], 1)
        self.assertTrue(any("downloads" in s for s in report["warnings"]))

    def test_hybrid_nvidia_and_intel_are_distinct_and_no_pci_data_leaks(self):
        self.pci("0000:01:00.0", "0x10de", "0x030200")
        self.pci("0000:00:02.0", "0x8086")
        self.pci("0000:01:00.1", "0x10de", "0x040300")
        report = self.linux("00000000:01:00.0, Example RTX, 6144, 1024")
        self.assertEqual({x["vendor"] for x in report["gpus"]}, {"nvidia", "intel"})
        self.assertEqual(len(report["gpus"]), 2)
        nvidia = next(x for x in report["gpus"] if x["vendor"] == "nvidia")
        self.assertEqual((nvidia["vram_total_mib"], nvidia["vram_available_mib"]), (6144, 1024))
        self.assertNotIn("0000:01:00", json.dumps(report))
        self.assertTrue(any("Vulkan" in s for s in report["recommendations"]))

    def test_amd_counts_reported_dedicated_memory_without_claiming_rocm(self):
        folder = self.pci("0000:03:00.0", "0x1002")
        self.put(folder + "/mem_info_vram_total", str(8192 * d.MIB))
        self.put(folder + "/mem_info_vram_used", str(768 * d.MIB))
        report = self.linux()
        self.assertEqual(report["gpus"][0]["vram_available_mib"], 7424)
        self.assertIn("check the exact GPU", " ".join(report["recommendations"]))

    def test_apple_darwin_does_not_launch_linux_probes(self):
        def unexpected():
            self.fail("NVIDIA binary invoked on non-Linux")
        report = d.snapshot(self.root, proc=self.proc, sys=self.sys, os_name="Darwin",
                            arch="arm64", probe_nvidia=unexpected, disk_usage=sizedisk(10240))
        self.assertFalse(report["platform"]["linux_runtime_target"])
        self.assertIn("Metal", " ".join(report["recommendations"]))
        self.assertIn("only exercised on Linux", " ".join(report["warnings"]))

    def test_cpu_only_and_failed_gpu_query_fall_back(self):
        report = self.linux("driver error instead of fields")
        self.assertFalse(report["gpus"])
        self.assertIn("CPU-only", " ".join(report["recommendations"]))
        self.assertIsNone(report["memory"]["available_mib"])

    def test_workflow_report_ignores_prompt_output_and_recomputes_only_pass_timings(self):
        path = self.put("r.json", json.dumps({"passed": 99, "cases": [
            {"passed": True, "seconds": 1.25, "answer": "sensitive text omitted"},
            {"passed": True, "seconds": 1.75}, {"passed": False, "seconds": 40},
            {"passed": True, "seconds": True}, {"passed": True, "seconds": -4},
        ]}))
        out = d.workflow_report(path)
        self.assertEqual(out, {"file": "r.json", "passed": 4, "total": 5,
                               "timed_passes": 2, "median_pass_seconds": 1.5,
                               "p95_pass_seconds": 1.75})

    def test_rejects_invalid_workflow_record(self):
        path = self.put("bad.json", '{"cases":[{"passed":"yes","seconds":1}]}')
        with self.assertRaises(ValueError):
            d.workflow_report(path)


if __name__ == "__main__":
    unittest.main()
