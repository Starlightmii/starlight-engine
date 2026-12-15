"""Public-entry, offline installer preview tests (simulated setup only)."""
import errno
import io
import shutil
import wave
import fcntl
import os
import select
import signal
import struct
import subprocess
import tempfile
import termios
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CMD = [shutil.which("bash") or "/bin/bash", str(ROOT / "scripts" / "orbit-demo.sh")]


class Terminal:
    def __init__(self, args, home, cols=82, rows=24, extra_env=None):
        self.master, slave = os.openpty()
        self.output = bytearray()
        env = dict(os.environ, TERM="xterm-256color", LC_ALL="C.UTF-8", HOME=home)
        env.pop("NO_COLOR", None)
        env.update(extra_env or {})
        self.size(cols, rows)
        self.proc = subprocess.Popen(CMD + args, stdin=slave, stdout=slave, stderr=slave,
                                     cwd=home, env=env)
        os.close(slave)

    def size(self, cols, rows):
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def _read(self, timeout):
        if select.select([self.master], [], [], timeout)[0]:
            try:
                self.output.extend(os.read(self.master, 65536))
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise

    def wait(self, piece, timeout=6):
        end = time.monotonic() + timeout
        while piece not in self.output and time.monotonic() < end:
            self._read(.06)
        assert piece in self.output, f"Missing {piece!r}; exit={self.proc.poll()}"

    def collect_for(self, seconds):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            self._read(min(.04, until-time.monotonic()))

    def key(self, key):
        os.write(self.master, key)

    def close(self):
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
                self.proc.wait(timeout=3)
        finally:
            os.close(self.master)


class OrbitPreview(unittest.TestCase):
    def test_plain_profiles_no_ansi(self):
        for name, summary in (("ui", "TERMINAL APP READY"), ("voice", "LOCAL VOICE PLAN"),
                              ("doctor", "PREFLIGHT COMPLETE")):
            for opts, extra_env in ((["--plain"], {}), ([], {"NO_COLOR": "1"})):
                with self.subTest(profile=name, opts=opts), tempfile.TemporaryDirectory() as home:
                    p = subprocess.run(CMD+["--profile", name]+opts, cwd=home, capture_output=True,
                                       env=dict(os.environ, TERM="xterm-256color", HOME=home, **extra_env), check=True)
                    self.assertIn(summary.encode()+b" [SIMULATED]", p.stdout)
                    self.assertNotIn(b"\x1b", p.stdout)
                    self.assertFalse(list(Path(home).iterdir()))

    def test_public_cli_help_and_invalid_profile(self):
        p = subprocess.run(CMD+["--help"], capture_output=True, check=True)
        for flag in (b"--profile", b"--plain", b"--fast", b"--sound", b"--inspect"):
            self.assertIn(flag, p.stdout)
        p = subprocess.run(CMD+["--profile", "invalid"], capture_output=True)
        self.assertEqual(p.returncode, 2)

    def test_animated_selection_pause_resize_and_quit(self):
        with tempfile.TemporaryDirectory() as home:
            term = Terminal([], home)
            self.addCleanup(term.close)
            term.wait(b"SELECT A SETUP PROFILE")
            term.key(b"\x1b[B")
            term.key(b"\r")
            term.wait(b"REVIEW SETUP PLAN")
            term.key(b"\r")
            term.wait(b"FLIGHT CHECK")
            term.key(b" ")
            term.wait(b"CHANNEL PAUSED")
            term.key(b"m")
            term.wait(b"STATIC")
            term.size(47, 20)
            term.key(b" ")
            term.key(b"s")
            term.wait(b"LOCAL VOICE PLAN")
            term.wait(b"100%")
            term.key(b"q")
            term.wait(b"Nothing was installed or changed.")
            for seq in (b"\x1b[?1049h", b"\x1b[?25l", b"\x1b[?25h", b"\x1b[?2004h", b"\x1b[?2004l", b"\x1b[?1049l"):
                self.assertIn(seq, term.output)
            self.assertEqual(term.proc.wait(timeout=2), 0)
            self.assertFalse(list(Path(home).iterdir()))

    def test_intro_skip_replay_and_telemetry_pty(self):
        with tempfile.TemporaryDirectory() as home:
            term = Terminal([], home, 79, 22)
            self.addCleanup(term.close)
            term.wait(b"BOOT / SEQUENCE")
            term.wait(b"WAKE THE ORBIT")
            term.key(b"\r")
            term.wait(b"SELECT A SETUP PROFILE")
            term.key(b"3t")
            term.wait(b"SETUP PLAN")
            term.wait(b"Clock 00.0s   Gate 0/3")
            term.wait(b"03 WAIT  PLAN REVIEW")
            term.key(b"b")
            limit = time.monotonic() + 2
            while term.output.count(b"BOOT / SEQUENCE") < 2 and time.monotonic() < limit:
                term._read(.08)
            self.assertGreaterEqual(term.output.count(b"BOOT / SEQUENCE"), 2)
            term.key(b"\x1b")
            term.key(b"q")
            term.wait(b"Nothing was installed or changed.")
            self.assertEqual(term.proc.wait(timeout=2), 0)
            self.assertIn(b"\x1b[?1049l", term.output)
            self.assertFalse(list(Path(home).iterdir()))

    def test_persona_and_recovery_drill_with_receipt(self):
        with tempfile.TemporaryDirectory() as home:
            term = Terminal(["--no-intro"], home, 86, 24)
            self.addCleanup(term.close)
            term.wait(b"MOONLIGHT")
            term.key(b"p")
            term.wait(b"ZERO TWO")
            term.key(b"x")
            term.wait(b"RECOVERY DRILL: ARMED")
            term.key(b"\r\rs")  # skip can't bypass a selected drill
            term.wait(b"PREFLIGHT BLOCKED")
            term.wait(b"Fixture Python 3.10; needs 3.11")
            term.key(b"r")
            term.wait(b"Acknowledge first: press A.")
            term.key(b"a")
            term.wait(b"Python 3.11 fixture selected.")
            term.key(b"rs")
            term.wait(b"SETUP RECEIPT")
            term.wait(b"Recovery: 1 retry completed.")
            term.key(b"l")
            term.wait(b"FLIGHT RECORDER / THIS PREVIEW")
            term.wait(b"MOCK FIXTURE SELECTED")
            term.wait(b"PREFLIGHT RETRIED")
            term.key(b"q")
            term.wait(b"Real next command: bash install.sh --open")
            term.wait(b"Preview only. Nothing was installed or changed.")
            self.assertEqual(term.proc.wait(timeout=2), 0)
            self.assertIn(b"\x1b[?25h", term.output)
            self.assertIn(b"\x1b[?1049l", term.output)
            self.assertFalse(list(Path(home).iterdir()))

    def test_drill_cancel_narrow_and_plain_walkthrough(self):
        with tempfile.TemporaryDirectory() as home:
            term = Terminal(["--no-intro", "--drill", "--profile", "doctor"], home, 45, 19)
            self.addCleanup(term.close)
            term.wait(b"PREFLIGHT BLOCKED")
            term.key(b"c")
            term.wait(b"SELECT A SETUP PROFILE")
            term.key(b"q")
            term.wait(b"Nothing was installed or changed.")
            self.assertEqual(term.proc.wait(timeout=2), 0)
            self.assertIn(b"\x1b[?1049l", term.output)
            plain = subprocess.run(CMD+["--plain","--drill","--persona","zero-two","--profile","doctor"],
                                   cwd=home, capture_output=True, check=True)
            self.assertIn(b"[BLOCKED SIMULATED]", plain.stdout)
            self.assertIn(b"Recovered after one simulated retry.", plain.stdout)
            self.assertIn(b"Real next command: bash install.sh --check", plain.stdout)
            self.assertIn(b"ZERO TWO", plain.stdout)
            self.assertNotIn(b"\x1b", plain.stdout)
            self.assertFalse(list(Path(home).iterdir()))

    def test_wizard_review_back_options_help_and_receipt(self):
        with tempfile.TemporaryDirectory() as home:
            term = Terminal(["--no-intro"], home, 108, 27)
            self.addCleanup(term.close)
            term.wait(b"SELECT A SETUP PROFILE")
            term.wait(b"AUDIO OFF")
            term.key(b"\r")
            term.wait(b"REVIEW SETUP PLAN")
            term.wait(b"1 [x] Open UI after install")
            term.wait(b"bash install.sh --open")
            term.key(b"\x1b")
            term.collect_for(.15)
            term.key(b"\r1\t ")
            term.wait(b"1 [ ] Open UI after install")
            term.wait(b"2 [x] Include gate trace")
            term.key(b"?")
            term.wait(b"KEYBOARD GUIDE")
            term.key(b"\x1b")
            term.key(b"\rs")
            term.wait(b"SETUP RECEIPT")
            term.key(b"q")
            term.wait(b"Real next command: bash install.sh\r\n")
            term.wait(b"RECEIPT TRACE\r\n")
            self.assertNotIn(b"APP HANDOFF >", term.output)
            self.assertEqual(term.proc.wait(timeout=2), 0)
            self.assertIn(b"\x1b[?25h", term.output)
            self.assertFalse(list(Path(home).iterdir()))

    def test_keyboard_guide_scrolls_and_preserves_compact_review(self):
        with tempfile.TemporaryDirectory() as home:
            term = Terminal(["--reduced-motion"], home, 42, 11)
            self.addCleanup(term.close)
            term.wait(b"STARLIGHT / SIMULATION")
            term.key(b"\r1?")
            term.wait(b"KEYBOARD GUIDE")
            term.wait(b"? close")
            self.assertNotIn(b"No setup commands", term.output)
            term.key(b"\x1b[F")
            term.wait(b"No setup commands")
            term.size(80, 24)
            term.key(b"\x1b[H")
            term.wait(b"CHOOSE / Arrows")
            term.key(b"?")
            term.wait(b"1 [ ] Open UI after install")
            term.key(b"q")
            self.assertEqual(term.proc.wait(timeout=2), 0)
            self.assertFalse(list(Path(home).iterdir()))

    def mock_path(self, fixture):
        p = Path(fixture)
        (p / "python3").symlink_to(shutil.which("python3"))
        return {"PATH": str(p)}

    def mock_sink(self, fixture, name, source):
        sink = Path(fixture) / name
        sink.write_text(f"#!{shutil.which('python3')}\n"+source)
        sink.chmod(0o700)

    def test_sound_opt_in_wav_fallback_and_disable_without_real_playback(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as fixture:
            env = self.mock_path(fixture)
            recorded = Path(fixture) / "captured.wav"
            self.mock_sink(fixture, "pw-play", "raise SystemExit(1)\n")
            self.mock_sink(fixture, "paplay", f"from pathlib import Path\nimport sys\n"
                           f"Path({str(recorded)!r}).write_bytes(sys.stdin.buffer.read())\n")
            term = Terminal(["--no-intro"], home, 104, 23, env)
            self.addCleanup(term.close)
            term.wait(b"AUDIO OFF")
            term.collect_for(.22)
            self.assertFalse(recorded.exists(), "Should not invoke audio by default")
            term.key(b"k")
            term.wait(b"AUDIO ON")
            deadline = time.monotonic()+2
            while not recorded.exists() and time.monotonic()<deadline:
                term.collect_for(.07)
            term.collect_for(.10)
            pcm=recorded.read_bytes()
            with wave.open(io.BytesIO(pcm)) as wav:
                self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()), (1,2,16000))
                samples=struct.unpack("<"+"h"*wav.getnframes(),wav.readframes(wav.getnframes()))
                self.assertLessEqual(wav.getnframes(),1760)
                self.assertEqual((samples[0],samples[-1]),(0,0))
                self.assertGreater(max(samples),500)
                self.assertLess(max(map(abs,samples)),3000)
            term.key(b"k\r")
            term.wait(b"REVIEW SETUP PLAN")
            term.collect_for(.25)
            self.assertEqual(recorded.read_bytes(),pcm, "Disabled audio should not send review cue")
            term.key(b"q")
            self.assertEqual(term.proc.wait(timeout=2),0)
            self.assertFalse(list(Path(home).iterdir()))

    def test_missing_sound_and_hung_sink_stay_responsive_and_reap(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as fixture:
            env = self.mock_path(fixture)
            term = Terminal(["--no-intro","--sound"],home,105,23,env)
            self.addCleanup(term.close)
            term.wait(b"AUDIO UNAVAILABLE")
            term.key(b"\r")
            term.wait(b"REVIEW SETUP PLAN")
            term.key(b"q")
            self.assertEqual(term.proc.wait(timeout=2),0)
            pidfile=Path(fixture)/"sink.pid"
            self.mock_sink(fixture,"pw-play",f"import os, sys, time\nfrom pathlib import Path\n"
                          f"sys.stdin.buffer.read()\nPath({str(pidfile)!r}).write_text(str(os.getpid()))\n"
                          "time.sleep(12)\n")
            term = Terminal(["--no-intro","--sound"],home,105,23,env)
            self.addCleanup(term.close)
            term.wait(b"AUDIO ON")
            term.key(b"\r")
            term.wait(b"REVIEW SETUP PLAN")
            term.wait(b"AUDIO UNAVAILABLE",timeout=2)
            pid=int(pidfile.read_text())
            self.assertFalse(Path(f"/proc/{pid}").exists())
            term.key(b"q")
            term.wait(b"\x1b[?1049l")
            self.assertEqual(term.proc.wait(timeout=2),0)
            self.assertFalse(list(Path(home).iterdir()))
            plain=subprocess.run(CMD+["--plain","--sound"],env=dict(os.environ,**env),
                                 capture_output=True,check=True)
            self.assertIn(b"Sound is muted in plain output.",plain.stdout)

    def test_host_inspection_pty_real_size_narrow_scroll_and_return(self):
        with tempfile.TemporaryDirectory() as home:
            term = Terminal(["--no-intro"], home, 80, 24, {"COLORTERM":"truecolor"})
            self.addCleanup(term.close)
            term.wait(b"SELECT A SETUP PROFILE")
            term.key(b"i")
            term.wait(b"REAL HOST INSPECTION")
            term.wait(b"Terminal: 80x24 | 24-bit (advertised)")
            term.wait(b"Checkout launcher: found")
            term.wait(b"SUGGESTED NEXT STEPS")
            term.size(42,11)
            term.wait(b"Terminal: 42x11 | 24-bit (advertised)")
            term.key(b"\x1b[6~\x1b[6~\x1b[6~")
            term.wait(b"Services and packages are not tested.")
            term.key(b"\x1bi")  # close, then reopen and reset scroll position
            term.collect_for(.17)
            self.assertGreaterEqual(term.output.count(b"REAL HOST INSPECTION"),2)
            term.key(b"iq")
            term.wait(b"\x1b[?1049l")
            self.assertEqual(term.proc.wait(timeout=2),0)
            self.assertFalse(list(Path(home).iterdir()))

    def test_plain_inspection_never_invokes_path_tools_or_changes_home(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as fixture:
            env = self.mock_path(fixture)
            marker = Path(home) / "external-tool-was-run"
            copied = Path(fixture) / "scripts/orbit-demo.sh"
            copied.parent.mkdir()
            shutil.copyfile(CMD[1],copied)
            for name in ("git", "curl", "python3.11", "systemctl", "pw-play", "starlight"):
                self.mock_sink(fixture,name,
                              f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
            p=subprocess.run([CMD[0],str(copied),"--inspect","--sound"],check=True,cwd=home,
                             env=dict(os.environ,HOME=home,TERM="dumb",**env),capture_output=True)
            for expected in (b"REAL HOST INSPECTION",b"Terminal: not a TTY | plain",
                             b"Git: found | curl: found",b"systemd tools: missing one or both",
                             b"Sound players: pw-play (not tested)",b"Checkout files: incomplete",
                             b"Missing: main.py",b"No helper commands run, network used, services queried"):
                self.assertIn(expected,p.stdout)
            self.assertNotIn(b"\x1b",p.stdout)
            self.assertNotIn(b"[SIMULATED]",p.stdout)
            self.assertFalse(list(Path(home).iterdir()))
            self.assertEqual(len(list(copied.parent.iterdir())),1)

    def test_flight_recorder_entry_wide_and_narrow_freezes_and_records_skip(self):
        with tempfile.TemporaryDirectory() as home:
            term = Terminal(["--no-intro","--profile","ui","--reduced-motion"],home,124,28)
            self.addCleanup(term.close)
            term.wait(b"FLIGHT CHECK")
            term.key(b"l")
            term.wait(b"FLIGHT RECORDER / THIS PREVIEW")
            term.wait(b"TIMELINE FROZEN")
            term.wait(b"EVENT DETAIL")
            term.wait(b"2/2 EVENTS")
            term.collect_for(1.6)  # Longer than the first gate; it must not advance here.
            self.assertNotIn(b"3/3 EVENTS",term.output)
            term.size(40,11)
            term.wait(b"L/Esc Back")
            term.key(b"\x1b[A")
            term.wait(b"1/2 EVENTS")
            term.wait(b"TERMINAL UI profile. This run")
            term.key(b"\x1b")
            term.key(b" s")
            term.wait(b"TERMINAL APP READY")
            term.key(b"l")
            term.wait(b"READ-ONLY TIMELINE")
            term.wait(b"5/5 EVENTS")
            term.wait(b"RECEIPT READY")
            term.key(b"\x1b[A")
            term.wait(b"4/5 EVENTS")
            term.wait(b"PROGRESS SKIPPED")
            term.wait(b"Advanced to the receipt without")
            term.key(b"\x1b[A")
            term.wait(b"3/5 EVENTS")
            term.wait(b"RUN PAUSED")
            term.key(b"q")
            term.wait(b"TERMINAL APP READY [SIMULATED]")
            self.assertEqual(term.proc.wait(timeout=2),0)
            self.assertIn(b"\x1b[?1049l",term.output)
            self.assertFalse(list(Path(home).iterdir()))

    def test_cinematic_stage_transition_and_progress_wide_and_compact(self):
        with tempfile.TemporaryDirectory() as home:
            term = Terminal(["--no-intro", "--profile", "ui"],home,124,28)
            self.addCleanup(term.close)
            term.wait(b"SCENE  01/05   RADAR SWEEP")
            term.wait(b"NEXT / SOURCE ACQUISITION")
            term.wait(b"ACTIVE GATE / SIMULATION")
            term.wait(b"SCENE  02/05   WARP CORRIDOR")
            term.wait(b"PASS / Runtime requirements cleared")
            term.size(44,20)
            term.wait(b"03 / 05    RUNTIME ASSEMBLY")
            term.wait(b"RUNTIME FOUNDRY")
            term.wait(b"PASS / Source located")
            self.assertRegex(term.output,rb"GATE \s*\d+%  /  RUN \s*\d+%")
            term.key(b"s")
            term.wait(b"SETUP RECEIPT")
            term.key(b"q")
            term.wait(b"Nothing was installed or changed.")
            self.assertEqual(term.proc.wait(timeout=2),0)
            self.assertIn(b"\x1b[?1049l",term.output)
            self.assertFalse(list(Path(home).iterdir()))

    def test_phase_geometry_changes_without_relying_on_color(self):
        script = (ROOT / "scripts" / "orbit-demo.sh").read_text(encoding="utf-8")
        embedded = script.split("<<'ORBIT_PYTHON'\n", 1)[1].rsplit("\nORBIT_PYTHON", 1)[0]
        ns = {"__name__": "_orbit_geometry_test"}
        exec(compile(embedded, "Orbit geometry fixture", "exec"), ns)
        orb = ns["orb"]
        # Occupied cells only: palette changes do not count as a new shape.
        def silhouette(frame):
            return tuple(tuple(ch!=" " for ch in row.removesuffix(ns["RESET"])) for row in frame)
        self.assertNotEqual(ns["palette"](0, False, 0), ns["palette"](0, False, 1))
        self.assertNotEqual(ns["palette"](0, True, 0), ns["palette"](0, True, 1))
        ink = ("", "", "", "")
        images = [silhouette(orb(38,13,.51,i,ink)) for i in range(4)]
        self.assertEqual(len(set(images)),4)
        for phase, image in enumerate(images):
            self.assertNotEqual(silhouette(orb(38,13,1.21,phase,ink)),image)
        self.assertNotEqual(silhouette(orb(38,13,.21,0,ink,"boot")), images[0])
        extra = [silhouette(orb(38,13,.61,3,ink,"run",stage,.45))
                 for stage in ns["EXTRA_INSTRUMENTS"]]
        self.assertEqual(len(set(images+extra)),8)
        for stage, image in zip(ns["EXTRA_INSTRUMENTS"],extra):
            self.assertTrue(silhouette(orb(38,13,1.51,3,ink,"run",stage,.45))!=image, stage)
        self.assertNotEqual(silhouette(orb(38,13,.61,3,ink,progress=.14)),
                            silhouette(orb(38,13,.61,3,ink,progress=.86)))


    def test_split_arrow_and_cadence(self):
        with tempfile.TemporaryDirectory() as home:
            term=Terminal(["--no-intro","--fps","12"],home,85,24)
            self.addCleanup(term.close)
            term.wait(b"12 FPS")
            term.key(b"\x1b")
            term.collect_for(.027)
            term.key(b"[B")
            term.key(b"f")
            term.wait(b"24 FPS")
            term.key(b"\r\r")
            term.wait(b"FLIGHT CHECK")
            term.key(b"s")
            term.wait(b"LOCAL VOICE PLAN")
            term.key(b"q")
            self.assertEqual(term.proc.wait(timeout=2),0)
            self.assertFalse(list(Path(home).iterdir()))

    def test_reduced_motion_option_and_key_decoder(self):
        source=Path(CMD[1]).read_text()
        embedded=source.split("<<'ORBIT_PYTHON'\n",1)[1].rsplit("\nORBIT_PYTHON",1)[0]
        ns={"__name__":"_orbit_keys"}
        exec(compile(embedded,"Orbit keys fixture","exec"),ns)
        keys=ns["KeyDecoder"]()
        self.assertEqual(keys.feed(b"\x1b",0),[])
        self.assertEqual(keys.feed(b"[",.02),[])
        self.assertEqual(keys.feed(b"B",.03),["down"])
        self.assertEqual(keys.feed(b"\x1b",.10),[])
        self.assertEqual(keys.feed(b"",.19),["\x1b"])
        self.assertEqual(keys.feed(b"\x1b[200~qPkr\x1b[201~f",.2),["f"])
        with tempfile.TemporaryDirectory() as home:
            term=Terminal(["--reduced-motion"],home)
            self.addCleanup(term.close)
            term.wait(b"STATIC")
            self.assertNotIn(b"ALIGN THE RING ARRAY",term.output)
            term.key(b"q")
            self.assertEqual(term.proc.wait(timeout=2),0)

    def test_fast_and_interrupted_preview_restore_terminal(self):
        with tempfile.TemporaryDirectory() as home:
            term = Terminal(["--profile", "doctor", "--fast"], home, 54, 20)
            self.addCleanup(term.close)
            term.wait(b"PREFLIGHT COMPLETE [SIMULATED]")
            self.assertEqual(term.proc.wait(timeout=2), 0)
            self.assertIn(b"\x1b[?1049l", term.output)
            term = Terminal(["--profile", "ui"], home)
            self.addCleanup(term.close)
            term.wait(b"FLIGHT CHECK")
            term.proc.send_signal(signal.SIGINT)
            term.wait(b"Orbit preview interrupted.")
            self.assertEqual(term.proc.wait(timeout=2), 130)
            self.assertIn(b"\x1b[?1049l", term.output)
            self.assertIn(b"\x1b[?25h", term.output)


if __name__ == "__main__":
    unittest.main()
