import fcntl
import importlib.util
import io
import json
import os
import pathlib
import pty
import select
import shutil
import signal
import struct
import subprocess
import sys
import termios
import time
import tempfile
import unittest
import wave
from unittest.mock import patch

ENTRY = pathlib.Path(__file__).with_name("starlight-orbit-demo.py")
spec = importlib.util.spec_from_file_location("orbit", ENTRY)
orbit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(orbit)

class Process:
    def __init__(self, width, height, *args, env=None):
        self.fd, self.slave = pty.openpty()
        self.resize(width, height)
        self.before = termios.tcgetattr(self.slave)
        e = os.environ | {"TERM": "xterm-256color", "LANG": "C.UTF-8"} | (env or {})
        self.p = subprocess.Popen([sys.executable, str(ENTRY), *args], env=e, stdin=self.slave,
                                  stdout=self.slave, stderr=self.slave, start_new_session=True)
        self.data = b""

    def resize(self, width, height):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))
        if hasattr(self, "p"):
            self.p.send_signal(signal.SIGWINCH)

    def expect(self, marker, seconds=3):
        deadline = time.monotonic() + seconds
        while marker not in self.data and time.monotonic() < deadline:
            if select.select([self.fd], [], [], .05)[0]:
                self.data += os.read(self.fd, 65536)
        if marker not in self.data:
            raise AssertionError(f"{marker!r} not found: {self.data[-1200:]!r}")
        self.data = self.data[self.data.index(marker) + len(marker):]

    def send(self, data):
        os.write(self.fd, data)

    def close(self):
        self.p.send_signal(signal.SIGTERM) if self.p.poll() is None else None
        self.p.wait(timeout=3)
        os.close(self.fd)
        os.close(self.slave)

class Model(unittest.TestCase):
    def run_until(self, state, phase, max_ticks=900):
        for _ in range(max_ticks):
            if state.phase == phase:
                return
            state.tick(.04)
        self.fail(f"failed to reach {phase}")

    def test_nominal(self):
        o = orbit.Orbit("studio", "nominal")
        o.start()
        self.run_until(o, "done")
        self.assertEqual(o.progress, 1)
        self.assertTrue(any("no system changes" in x for x in o.events))

    def test_existing_model_skips_transfer_and_ui_only_skips_verification(self):
        self.assertTrue(orbit.inspect_model_sample("balanced", "reuse"))
        self.assertFalse(orbit.inspect_model_sample("balanced", "bad"))
        self.assertIsNone(orbit.inspect_model_sample("balanced", "ui"))
        for source in ("reuse", "ui"):
            state = orbit.Orbit("balanced", "offline", model_source=source)
            state.start()
            self.run_until(state, "done")
            result = state.result()
            self.assertFalse(result["model_transfer_simulated"])
            self.assertFalse(result["runtime_vram_measured"])
            self.assertEqual(state.stage_label(2)[1], "SKIPPED")
            self.assertEqual(result["retries"], 0)
            if source == "reuse":
                self.assertEqual(result["sample_bytes"], 24*1024)
                self.assertEqual(result["sample_sha256"], result["expected_sample_sha256"])
            else:
                self.assertEqual(state.stage_label(3)[1], "SKIPPED")
                self.assertEqual(result["sample_bytes"], 0)
                self.assertIsNone(result["sample_sha256"])
        with self.assertRaises(ValueError):
            orbit.Orbit("balanced", "nominal", model_source="bad").start()

    def test_lost_ack_remains_unconfirmed_without_matching_status(self):
        state = orbit.Orbit("studio", "lost-ack")
        state.start()
        self.run_until(state, "unconfirmed")
        pending = state.result()
        self.assertEqual(pending["outcome"], "unconfirmed")
        self.assertFalse(pending["result_confirmed"])
        self.assertEqual(state.simulated_applies, 1)
        ticket = state.fixture_receipt
        state.fixture_receipt = ("wrong",)
        self.assertFalse(state.check_result())
        for _ in range(100):
            self.assertFalse(state.tick(.2))
        self.assertFalse(state.retry())
        self.assertFalse(state.start())
        self.assertEqual(state.simulated_applies, 1)
        state.fixture_receipt = ticket
        self.assertTrue(state.check_result())
        self.assertFalse(state.check_result())
        self.assertEqual(state.result()["simulated_apply_count"], 1)
        self.assertEqual(state.result()["status_check_count"], 2)
        self.assertTrue(state.result()["result_confirmed"])

    def test_faults(self):
        for scenario, index in (("offline", 2), ("checksum", 3)):
            with self.subTest(scenario=scenario):
                o = orbit.Orbit("lite", scenario)
                o.start()
                self.run_until(o, "hold")
                self.assertEqual(o.index, index)
                self.assertFalse(any("complete / LINK" in x for x in o.events))
                self.assertTrue(o.retry())
                self.assertFalse(o.retry())
                self.run_until(o, "done")
                o.start()
                self.run_until(o, "hold")
                self.assertEqual(o.index, index)

    def test_offline_retry_keeps_bytes(self):
        o = orbit.Orbit("balanced", "offline")
        o.start()
        self.run_until(o, "hold")
        saved = bytes(o.staged)
        self.assertGreater(len(saved), 0)
        self.assertLess(len(saved), orbit.SAMPLE_CHUNKS * orbit.CHUNK_SIZE)
        self.assertTrue(o.retry())
        self.assertEqual(bytes(o.staged), saved)
        self.run_until(o, "done")
        self.assertEqual(bytes(o.staged), orbit.sample_payload("balanced"))
        self.assertEqual(o.expected, o.observed)

    def test_checksum_retry_discards_corruption(self):
        o = orbit.Orbit("studio", "checksum")
        o.start()
        self.run_until(o, "hold")
        self.assertNotEqual(o.expected, o.observed)
        self.assertEqual(o.chunks, orbit.SAMPLE_CHUNKS)
        self.assertTrue(o.retry())
        self.assertEqual(o.index, 2)
        self.assertEqual(o.staged, bytearray())
        self.run_until(o, "done")
        self.assertEqual(o.expected, o.observed)
        self.assertEqual(o.attempts, 1)
        o.profile = "lite"
        o.reset()
        self.assertEqual((o.phase, o.attempts, o.observed, o.chunks), ("review", 0, "", 0))

    def test_pause(self):
        o = orbit.Orbit("studio", "nominal")
        o.start()
        o.tick(1)
        o.phase = "paused"
        o.tick(30)
        self.assertEqual(o.elapsed, 1)

    def test_rollback_cannot_activate(self):
        o = orbit.Orbit("balanced", "offline")
        o.start()
        self.run_until(o, "hold")
        self.assertTrue(o.abandon())
        self.assertFalse(o.retry())
        self.run_until(o, "cancelled")
        self.assertEqual(o.retired, 2)
        self.assertEqual(o.progress, 0.0)
        self.assertFalse(any("complete / LINK" in event for event in o.events))

    def test_all_cues_are_distinct_valid_pcm(self):
        sounds = set()
        for label in orbit.CUES:
            cue = orbit.make_cue(label)
            sounds.add(cue)
            with wave.open(io.BytesIO(cue)) as f:
                self.assertEqual((f.getnchannels(), f.getsampwidth(), f.getframerate()), (1, 2, 16000))
                self.assertTrue(.10 < f.getnframes() / f.getframerate() < 1.1)
                self.assertTrue(any(f.readframes(f.getnframes())))
        self.assertEqual(len(sounds), len(orbit.CUES))

    def test_banks_and_volume_produce_distinct_safe_pcm(self):
        import struct
        def samples(theme, volume):
            with wave.open(io.BytesIO(orbit.make_cue("done", theme, volume)), "rb") as f:
                return struct.unpack("<" + "h" * f.getnframes(), f.readframes(f.getnframes()))
        quiet = samples("orbit", 20)
        loud = samples("orbit", 100)
        self.assertEqual(max(map(abs, samples("orbit", 0))), 0)
        self.assertLess(max(map(abs, quiet)), max(map(abs, loud)))
        self.assertLess(max(map(abs, loud)), 13501)
        self.assertNotEqual(loud, samples("soft", 100))

    @unittest.skipUnless(shutil.which("ffplay") and hasattr(os, "memfd_create"), "ffplay/memfd unavailable")
    def test_audio_backend_reads_memory_only(self):
        from types import SimpleNamespace
        c = SimpleNamespace(beep=lambda: self.fail("Unexpected bell"), error=RuntimeError)
        audio = orbit.Sound(c)
        audio.player = (shutil.which("ffplay"), "-nodisp", "-autoexit", "-loglevel", "error")
        # Dummy SDL validates decoding/playback without sending sound to speakers.
        with patch.dict(os.environ, {"SDL_AUDIODRIVER": "dummy"}):
            try:
                audio.play("done")
                self.assertIsNotNone(audio.child)
                self.assertEqual(audio.child.wait(timeout=4), 0)
            finally:
                audio.stop()

    def test_sound_falls_back_to_bell(self):
        from types import SimpleNamespace
        calls = []
        c = SimpleNamespace(beep=lambda: calls.append("bell"), error=RuntimeError)
        audio = orbit.Sound(c)
        audio.player = None
        audio.play("start")
        self.assertEqual(calls, ["bell"])

    def test_log_bounded(self):
        o = orbit.Orbit("studio", "nominal")
        for i in range(700):
            o.log(str(i))
        self.assertEqual(o.events, [str(i) for i in range(664, 700)])

class Entry(unittest.TestCase):
    def command(self, *args):
        return subprocess.run([sys.executable, str(ENTRY), *args], capture_output=True, timeout=6)

    def test_non_tty(self):
        result = self.command()
        self.assertEqual(result.returncode, 0)
        self.assertIn(b"Nothing downloaded or installed", result.stdout)
        self.assertNotIn(b"\x1b", result.stdout)

    def test_json(self):
        result = self.command("--json", "--profile", "lite", "--scenario", "offline")
        data = json.loads(result.stdout)
        self.assertEqual(data["components"], ["Local model", "Terminal"])
        self.assertFalse(data["installed"])
        self.assertFalse(data["network_used"])
        self.assertEqual(data["scenario"], "offline")
        self.assertEqual(len(data["stages"]), 6)

    def test_headless_verify_demo(self):
        r = self.command("--verify-demo", "--profile", "studio")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertTrue(data["passed"])
        self.assertFalse(data["installed"])
        self.assertFalse(data["network_used"])
        self.assertEqual([row["retries"] for row in data["scenarios"]], [0, 1, 1, 0])
        for row in data["scenarios"]:
            self.assertEqual(row["sample_sha256"], row["expected_sample_sha256"])
            self.assertEqual(row["sample_bytes"], 24 * 1024)
            self.assertEqual(row["profile"], "studio")

    def test_recovery_receipts_keep_distinct_byte_counts(self):
        r = self.command("--verify-demo", "--profile", "lite")
        self.assertEqual(r.returncode, 0)
        data = json.loads(r.stdout)
        self.assertTrue(data["simulated"])
        nominal, offline, checksum = data["scenarios"][:3]
        self.assertEqual([r["resumed_sample_bytes"] for r in (nominal, offline, checksum)],
                         [0, int(.54 * orbit.SAMPLE_CHUNKS) * orbit.CHUNK_SIZE, 0])
        self.assertEqual([r["discarded_corrupt_sample_bytes"] for r in (nominal, offline, checksum)],
                         [0, 0, orbit.SAMPLE_CHUNKS * orbit.CHUNK_SIZE])
        self.assertNotIn(os.path.expanduser("~"), r.stdout.decode())

    def test_interactive_receipt_requires_tty(self):
        result = self.command("--receipt")
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"use --verify-demo", result.stderr)
        self.assertEqual(result.stdout, b"")

    def test_existing_model_paths_in_real_terminal(self):
        t = Process(86, 29, "--guided", "--reduced-motion")
        try:
            t.expect(b"GUIDED SETUP")
            t.send(b"y")
            t.expect(b"MODEL PREFLIGHT")
            t.send(b"\x1bOC\n")
            t.expect(b"HASH MATCH")
            t.send(b"\n")
            t.expect(b"transfer skipped")
            t.send(b"\nf")
            t.expect(b"Nothing was installed.", seconds=14)
            t.send(b"y")
            t.expect(b"MODEL PREFLIGHT")
            t.send(b"\x1bOC\n")
            t.expect(b"HASH MISMATCH")
            t.send(b"\x1bOC\n")
            t.expect(b"UI ONLY: model transfer")
            t.send(b"q")
            self.assertEqual(t.p.wait(timeout=3), 0)
        finally:
            t.close()

    def test_audio_preview(self):
        r = self.command("--audio-preview", "--sound-theme", "soft")
        self.assertEqual(r.returncode, 0, r.stderr)
        with wave.open(io.BytesIO(r.stdout), "rb") as f:
            self.assertGreater(f.getnframes()/f.getframerate(), 4.5)
        result = self.command("--volume", "101")
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"between 0 and 100", result.stderr)

    def test_sound_controls_in_real_terminal(self):
        t = Process(74, 22, "--sound", "--volume", "40", "--reduced-motion",
                    env={"SDL_AUDIODRIVER":"dummy"})
        try:
            t.expect(b"ORBIT 40%")
            t.send(b"t")
            t.expect(b"SOF")
            t.send(b"]b")
            t.expect(b"MUTED")
            t.send(b"l")
            t.expect(b"Sound theme soft")
            t.expect(b"Sound volume 45%")
            t.send(b"q")
            self.assertEqual(t.p.wait(timeout=3), 0)
            self.assertEqual(t.before, termios.tcgetattr(t.slave))
        finally:
            t.close()

    def test_sound_lab_uses_generated_signal(self):
        for cue, _ in orbit.SOUND_CUES:
            self.assertEqual(orbit.cue_peaks(cue, "orbit", 0), (0,) * 24)
            full = orbit.cue_peaks(cue, "orbit", 100)
            self.assertGreater(max(full), max(orbit.cue_peaks(cue, "orbit", 30)))
            self.assertNotEqual(full, orbit.cue_peaks(cue, "soft", 100))

    @unittest.skipUnless(hasattr(os, "memfd_create"), "needs Linux memory-backed files")
    def test_sound_lab_routes_only_explicit_auditions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            player = root / "pw-play"
            player.write_text("#!/bin/sh\ncat \"$1\" > \"$ORBIT_TEST_AUDIO\"\n")
            player.chmod(0o700)
            out = root / "sound.wav"
            t = Process(48, 15, "--ascii", "--reduced-motion",
                        env={"PATH": directory + ":" + os.environ["PATH"],
                             "ORBIT_TEST_AUDIO": str(out)})
            def assert_cue(cue, theme):
                expected = orbit.make_cue(cue, theme, orbit.DEFAULT_VOLUME)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    if out.exists() and out.read_bytes() == expected:
                        return
                    time.sleep(.02)
                self.fail(f"Did not receive {cue}/{theme}")
            try:
                t.expect(b"U lab")
                t.send(b"u")
                t.expect(b"SOUND LAB")
                t.expect(b"SIGNAL [")
                t.send(b"\n\x1bOC")
                t.expect(b"TRANSFER")
                self.assertFalse(out.exists())
                t.send(b"b\n")
                t.expect(b"CUE SENT")
                assert_cue("transfer", "orbit")
                t.send(b"t")
                t.expect(b"SOFT")
                self.assertEqual(out.read_bytes(), orbit.make_cue("transfer", "orbit"))
                t.send(b"\n")
                assert_cue("transfer", "soft")
                t.send(b"u")
                t.expect(b"ENTER to launch")
                t.send(b"q")
                self.assertEqual(t.p.wait(timeout=3), 0)
                self.assertEqual(t.before, termios.tcgetattr(t.slave))
            finally:
                t.close()

    @unittest.skipUnless(hasattr(os, "memfd_create"), "needs Linux memory-backed files")
    def test_lost_ack_has_no_early_success_cue(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            player = root / "pw-play"
            player.write_text("#!/bin/sh\nout=$(mktemp \"$ORBIT_CAPTURE/cue.XXXXXX\") && cat \"$1\" > \"$out\"\n")
            player.chmod(0o700)
            t = Process(86, 29, "--sound", "--scenario", "lost-ack", "--receipt",
                        env={"PATH": directory + ":" + os.environ["PATH"], "ORBIT_CAPTURE": str(root)})
            def count(cue):
                wav = orbit.make_cue(cue)
                return sum(path.read_bytes() == wav for path in root.glob("cue.*"))
            try:
                t.expect(b"ENTER to launch")
                t.send(b"\nf")
                t.expect(b"Result not confirmed", seconds=15)
                t.send(b"\nravu")
                t.expect(b"Result not confirmed. No second apply.")
                t.send(b"v")
                t.expect(b"C check result")
                time.sleep(.22)
                self.assertGreater(count("hold"), 0)
                self.assertEqual(count("done"), 0)
                t.send(b"cc")
                t.expect(b"Nothing was installed.")
                until = time.monotonic()+2
                while count("done") != 1 and time.monotonic() < until:
                    time.sleep(.03)
                self.assertEqual(count("done"), 1)
                t.send(b"q")
                t.expect(b'"result_confirmed": true')
                t.expect(b'"simulated_apply_count": 1')
                t.expect(b'"status_check_count": 1')
                self.assertEqual(t.p.wait(timeout=3), 0)
            finally:
                t.close()

    def test_explore_routes_on_minimum_terminal_without_starting(self):
        targets = (b"GUIDED SETUP", b"MODEL PREFLIGHT", b"INSTALL PLAN",
                   b"INSTALL PLAN", b"INSTALL PLAN", b"SOUND LAB")
        scenarios = ("nominal","nominal","offline","checksum","lost-ack","nominal")
        for index, marker in enumerate(targets):
            with self.subTest(index=index):
                t = Process(48, 15, "--explore", "--receipt", "--reduced-motion")
                try:
                    t.expect(b"EXPLORE ORBIT")
                    t.send(b"\x1bOB" * index + b"\n")
                    t.expect(marker)
                    t.send(b"\x1b")
                    t.expect(b"EXPLORE ORBIT")
                    t.send(b"q")
                    t.expect(b'"outcome": "not_started"')
                    t.expect(('"scenario": "' + scenarios[index] + '"').encode())
                    t.expect(b'"simulated_apply_count": 0')
                    self.assertEqual(t.p.wait(timeout=3), 0)
                finally:
                    t.close()

    def test_explore_visible_from_default_start(self):
        t = Process(84, 24, "--reduced-motion")
        try:
            t.expect(b"E explore")
            t.send(b"e")
            t.expect(b"EXPLORE ORBIT")
            t.send(b"\x1b")
            t.expect(b"ENTER to launch")
            t.send(b"q")
            self.assertEqual(t.p.wait(timeout=3), 0)
        finally:
            t.close()

    def test_invalid(self):
        self.assertEqual(self.command("--profile", "bogus").returncode, 2)

    def test_interactive_wide(self):
        t = Process(120, 34)
        try:
            t.expect(b"STARLIGHT ENGINE")
            t.expect("◆".encode())
            t.send(b"p")
            t.expect(b"LITE")
            t.send(b"i")
            t.expect(b"LOCAL READINESS")
            t.send(b"iq")
            self.assertEqual(t.p.wait(timeout=3), 0)
            self.assertEqual(t.before, termios.tcgetattr(t.slave))
        finally:
            t.close()

    def test_minimum_resize(self):
        t = Process(40, 12, "--ascii", "--no-color", "--reduced-motion")
        try:
            t.expect(b"Resize to at least")
            t.resize(56, 17)
            t.expect(b"ENTER to launch preview")
            t.send(b"?")
            t.expect(b"CONTROL DECK")
            t.send(b"q")
            self.assertEqual(t.p.wait(timeout=3), 0)
        finally:
            t.close()

    def test_guided_setup_real_terminal(self):
        t = Process(96, 28, "--guided", "--reduced-motion", "--ascii", "--no-color")
        try:
            t.expect(b"GUIDED SETUP")
            t.send(b"\x1bOC")  # cursor right in keypad mode: Balanced -> Lite
            t.expect(b"LITE")
            t.send(b"\t\x1bOC")  # move to scenario and select Offline
            t.expect(b"OFFLINE")
            t.send(b"\t\n")
            t.expect(b"INSTALL PLAN")
            t.expect(b"Example paths")
            t.send(b"\n")
            t.expect(b"Read local capabilities")
            t.send(b"q")
            self.assertEqual(t.p.wait(timeout=3), 0)
        finally:
            t.close()

    def test_compact_core_stops_and_accepts_input_while_paused(self):
        t = Process(52, 18, "--ascii", "--no-color")
        try:
            t.expect(b"ARM")
            t.send(b"\n ")
            t.expect(b"PAUSE")
            t.expect(b"Space to continue")
            time.sleep(.2)
            while select.select([t.fd],[],[],0)[0]:
                os.read(t.fd,65536)
            self.assertFalse(select.select([t.fd],[],[],.35)[0])
            t.send(b" ")
            t.expect(b"Read local capabilities")
            t.send(b"q")
            self.assertEqual(t.p.wait(timeout=3), 0)
            self.assertEqual(t.before, termios.tcgetattr(t.slave))
        finally:
            t.close()

    def test_compact_hold_pause_and_cancelled_receipt(self):
        t = Process(52, 17, "--receipt", "--scenario", "offline",
                    "--reduced-motion", "--no-color", "--ascii")
        try:
            t.expect(b"ENTER to launch preview")
            t.send(b"f\n ")
            t.expect(b"Space to continue")
            t.send(b" ")
            t.expect(b"R resume chunks", 8)
            t.send(b"x")
            t.expect(b"ABORT DEMO?")
            t.send(b"\n")
            t.expect(b"Nothing to restore.")
            t.send(b"q")
            t.expect(b'{"discarded_corrupt_sample_bytes"')
            t.expect(b'"discarded_on_cancel_sample_bytes": 12288')
            t.expect(b'"outcome": "cancelled"')
            t.expect(b'"simulated": true')
            self.assertEqual(t.p.wait(timeout=3), 0)
            self.assertEqual(t.before, termios.tcgetattr(t.slave))
        finally:
            t.close()

    def test_plan_rollback_and_receipt(self):
        t = Process(104, 28, "--reduced-motion", "--no-color")
        try:
            t.expect(b"ENTER to launch preview")
            t.send(b"v")
            t.expect(b"INSTALL PLAN")
            t.expect(b"Example paths only")
            t.send(b"v")
            t.send(b"f\n")
            t.expect(b"Read local capabilities")
            t.send(b"x")
            t.expect(b"ABORT DEMO?")
            t.send(b"\n")
            t.expect(b"Nothing to restore.")
            t.send(b"v")
            t.expect(b"MISSION RECEIPT")
            t.expect(b"Outcome: CANCELLED")
            t.send(b"q")
            self.assertEqual(t.p.wait(timeout=3), 0)
            self.assertEqual(t.before, termios.tcgetattr(t.slave))
        finally:
            t.close()

    def test_interactive_fault_and_recovery(self):
        t = Process(96, 26, "--scenario", "offline", "--ascii", "--reduced-motion")
        try:
            t.expect(b"ENTER to launch preview")
            t.send(b"f\n")
            t.expect(b"R to retry.", 8)
            t.send(b"r")
            t.expect(b"Nothing was installed.", 10)
            t.send(b"l")
            t.expect(b"FLIGHT RECORDER")
            t.expect(b"Receipt sealed")
            t.send(b"q")
            self.assertEqual(t.p.wait(timeout=3), 0)
        finally:
            t.close()

if __name__ == "__main__":
    unittest.main(verbosity=2)
