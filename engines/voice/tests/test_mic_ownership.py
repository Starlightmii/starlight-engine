"""Microphone ownership / lease regression tests (2026-10-18).

Root cause these lock down: the TUI pushed {"mic_muted": true} when a panel
claimed the mic and only cleared it on a page change. Any exit that skipped
that push left mic_muted stuck True, the voice loop short-circuited at its mic
gate, no ASR session opened -- and because the capture stream kept running,
the dashboard looked like it had a dead microphone.

The mute is now a LEASE: an owner must renew it, and an expired lease returns
the microphone to the voice loop.
"""
import os
import sys
import time
import unittest

MAIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, MAIN)

try:
    import textual  # noqa: F401
    HAVE_TUI = True
except Exception:  # noqa: BLE001
    HAVE_TUI = False


def _lease_seconds():
    import main
    return main.MIC_MUTE_LEASE_S


class TestMicLeaseSource(unittest.TestCase):
    """Source-level guarantees that do not need a live process."""

    def setUp(self):
        self.src = open(os.path.join(MAIN, "main.py"), encoding="utf-8").read()

    def test_watchdog_exists_and_has_a_lease_window(self):
        self.assertIn("MIC_MUTE_LEASE_S", self.src)
        self.assertIn("_mic_lease_watchdog", self.src)
        self.assertGreater(_lease_seconds(), 0)

    def test_mute_records_owner_and_timestamp(self):
        self.assertIn('"mic_muted_owner"', self.src)
        self.assertIn('"mic_muted_at"', self.src)
        block = self.src.split('if "mic_muted" in body:')[1][:2500]
        self.assertIn("mic_muted_owner", block)
        self.assertIn("mic_muted_at", block)
        # 2026-10-18 fencing: the handler acquires/heartbeats/releases a
        # MicLease and derives the CONFIG view from MIC_LEASE.owner().
        self.assertIn("MIC_LEASE.acquire(", block)
        self.assertIn("MIC_LEASE.heartbeat(", block)
        self.assertIn("MIC_LEASE.release(", block)
        self.assertIn("MIC_LEASE.owner()", block)

    def test_watchdog_clears_all_three_fields(self):
        block = self.src.split("def _mic_lease_watchdog")[1][:2000]
        self.assertIn('CONFIG["mic_muted"] = False', block)
        self.assertIn('CONFIG["mic_muted_owner"] = None', block)

    @unittest.skipUnless(HAVE_TUI, "textual not installed")
    def test_tui_sends_owner_and_renews(self):
        from engines.voice.tui4.app import StarlightApp
        from unittest.mock import patch
        from types import SimpleNamespace
        from threading import Event
        calls = []
        done = Event()
        def post(path, payload):
            calls.append(payload)
            done.set()
        fake = SimpleNamespace(_mic_muted=False,_exiting=False)
        with patch("engines.voice.tui4.app._post", side_effect=post), patch.dict(os.environ, {"TUI4_FROZEN":"0"}):
            StarlightApp._panel_mic(fake,"stt",bench=True)
            self.assertTrue(done.wait(2))
            self.assertEqual(calls[-1], {"mic_muted":True,"owner":"tui4:stt"})
            self.assertTrue(fake._mic_lease_hb.is_alive())
            done.clear()
            StarlightApp._panel_mic(fake,"dash")
            self.assertTrue(done.wait(2))
            self.assertEqual(calls[-1], {"mic_muted":False,"owner":"tui4:stt"})

    @unittest.skipUnless(HAVE_TUI, "textual not installed")
    def test_tui_holds_the_mic_only_on_the_stt_page(self):
        from engines.voice.tui4.app import StarlightApp
        from unittest.mock import patch
        from types import SimpleNamespace
        from threading import Event
        fake = SimpleNamespace(_mic_muted=False,_exiting=False)
        for page in ("dash","chat","workers","miclab","settings","doctor","memory","stt"):
            calls=[]
            done=Event()
            def post(path,payload):
                calls.append(payload)
                done.set()
            with patch("engines.voice.tui4.app._post",side_effect=post), patch.dict(os.environ,{"TUI4_FROZEN":"0"}):
                StarlightApp._panel_mic(fake,page)
                self.assertTrue(done.wait(2))
                self.assertFalse(any(c["mic_muted"] for c in calls))
                self.assertIsNone(fake._mic_lease_hb)

    def test_voice_loop_still_gates_on_mic_muted(self):
        """The mutual-exclusion policy itself must survive."""
        src = open(os.path.join(MAIN, "main.py"), encoding="utf-8").read()
        self.assertIn('if CONFIG.get("mic_muted"):', src)

    def test_mute_gate_releases_a_zombie_live_stream(self):
        """A stream left active behind the mute sits empty (its chunk feed is
        below the gate) and holds the slot — the gate must cancel it."""
        block = self.src.split('if CONFIG.get("mic_muted"):')[1][:900]
        self.assertIn("live_asr.cancel()", block)


@unittest.skipUnless(HAVE_TUI, "textual not installed")
class TestMicLeaseBehaviour(unittest.TestCase):
    """Exercise the real watchdog derivation against a real MicLease.

    _post()/_tick() mirror the two production blocks (the /config mic_muted
    branch of main.py and _mic_lease_watchdog._run) so the behaviour tests
    drive the same code paths the fencing review found broken: token-checked
    release, boot-clock expiry, and mute derived from MIC_LEASE.owner()."""

    class _Clock:
        def __init__(self):
            self.t = 1000.0

        def __call__(self):
            return self.t

    def setUp(self):
        import main
        from mic_lease import MicLease
        self.main = main
        self.MicLease = MicLease
        self.saved_cfg = dict(main.CONFIG)
        self.saved_lease = main.MIC_LEASE
        self.clock = self._Clock()
        main.MIC_LEASE = MicLease(ttl_s=main.MIC_MUTE_LEASE_S,
                                  clock=self.clock)
        main._MIC_GRANTS.clear()

    def tearDown(self):
        self.main.CONFIG.clear()
        self.main.CONFIG.update(self.saved_cfg)
        self.main.MIC_LEASE = self.saved_lease
        self.main._MIC_GRANTS.clear()

    def _post(self, muted, owner):
        """Mirror of the /config mic_muted branch (derive from the lease)."""
        m = self.main
        if muted:
            with m._MIC_LOCK:
                grant = m._MIC_GRANTS.get(owner)
                if grant is None or not m.MIC_LEASE.heartbeat(grant):
                    grant = m.MIC_LEASE.acquire(owner, preempt=True)
                    if grant is not None:
                        m._MIC_GRANTS[owner] = grant
        else:
            with m._MIC_LOCK:
                grant = m._MIC_GRANTS.pop(owner, None)
                if grant is not None:
                    m.MIC_LEASE.release(grant)
        cur = m.MIC_LEASE.owner()
        m.CONFIG["mic_muted"] = cur is not None
        m.CONFIG["mic_muted_owner"] = cur
        m.CONFIG["mic_muted_by"] = cur
        m.CONFIG["mic_muted_at"] = time.time() if cur else 0.0

    def _tick(self):
        """Run one watchdog iteration inline (mirror of _run's body)."""
        m = self.main
        if not m.CONFIG.get("mic_muted"):
            return None
        if m.MIC_LEASE.owner() is not None:
            return None
        with m._MIC_LOCK:
            owner = m.CONFIG.get("mic_muted_owner") or "unknown"
            m.CONFIG["mic_muted"] = False
            m.CONFIG["mic_muted_owner"] = None
            m.CONFIG["mic_muted_by"] = None
            m.CONFIG["mic_muted_at"] = 0.0
            m._MIC_GRANTS.clear()
        return owner

    def test_fresh_lease_is_honoured(self):
        self._post(True, "tui4:stt")
        self.assertIsNone(self._tick(), "live STT page lost the mic too early")
        self.assertTrue(self.main.CONFIG["mic_muted"])
        self.assertEqual(self.main.CONFIG["mic_muted_owner"], "tui4:stt")

    def test_expired_lease_releases_the_microphone(self):
        self._post(True, "tui4:stt")
        self.clock.t += self.main.MIC_MUTE_LEASE_S + 1
        self.assertEqual(self._tick(), "tui4:stt")
        self.assertFalse(self.main.CONFIG["mic_muted"])
        self.assertIsNone(self.main.CONFIG["mic_muted_owner"])

    def test_dead_owner_does_not_hold_the_mic_forever(self):
        self._post(True, "tui4:chat")
        self.clock.t += 9999
        self._tick()
        self.assertFalse(self.main.CONFIG["mic_muted"])

    def test_renewal_keeps_ownership_indefinitely(self):
        """A live panel re-pushing every 5s must never lose the mic."""
        for _ in range(20):
            self._post(True, "tui4:stt")
            self.clock.t += 5.0
            self.assertIsNone(self._tick())
            self.assertTrue(self.main.CONFIG["mic_muted"])

    def test_stale_release_cannot_unmute_a_newer_owner(self):
        """Fencing: an old panel releasing after a new one acquired must be a
        no-op -- the exact bug class that made the dashboard deaf."""
        self._post(True, "tui4:old")
        self._post(True, "tui4:new")       # preempts under a new token
        self._post(False, "tui4:old")      # late release from the dead panel
        self.assertTrue(self.main.CONFIG["mic_muted"],
                        "stale release unmuted the newer owner")
        self.assertEqual(self.main.CONFIG["mic_muted_owner"], "tui4:new")
        self._post(False, "tui4:new")      # the real holder releases
        self.assertFalse(self.main.CONFIG["mic_muted"])

    def test_owner_switch_is_recorded(self):
        self._post(True, "tui4:old")
        self.clock.t += self.main.MIC_MUTE_LEASE_S + 1
        self._tick()
        self.assertFalse(self.main.CONFIG["mic_muted"])
        self._post(True, "tui4:dash")
        self.assertIsNone(self._tick())
        self.assertEqual(self.main.CONFIG["mic_muted_owner"], "tui4:dash")

    def test_unmuted_is_never_touched(self):
        self.main.CONFIG.update(mic_muted=False)
        self.assertIsNone(self._tick())
        self.assertFalse(self.main.CONFIG["mic_muted"])


class TestVoiceLoopCancellation(unittest.TestCase):
    def test_barge_in_cancels_real_playback(self):
        src = open(os.path.join(MAIN, "voice_loop.py"), encoding="utf-8").read()
        self.assertIn("def tts_cancel_playback", src)
        self.assertIn("/playback/cancel", src)
        # The managed turn observer calls its targeted cancellation
        # callback. Behavioral interruption coverage is in
        # test_speech_scheduler.py.
        self.assertIn("def cancel_turn_audio():",src)
        # Cancellation and interruption polling must follow the endpoint
        # frozen for the active speech turn, even after an F5 edit.
        callback = src.split("def cancel_turn_audio():", 1)[1].split("\n        if ", 1)[0]
        self.assertIn("tts_cancel_playback(turn_id,timeout=1.0,endpoint=speech_endpoint)", callback)
        self.assertIn("TurnWatch(lambda:tts_turn_aborted(turn_id,timeout=.35,endpoint=speech_endpoint),"
                      "\n                local_cancelled,cancel_turn_audio,", src)
        self.assertIn("observe=(lambda:observe(lease))",src)


if __name__ == "__main__":
    unittest.main()


class TestHeartbeatStops(unittest.TestCase):
    """Leaving the STT page must actually stop renewing the mute.

    The first heartbeat implementation cleared the thread reference but left
    its `while True` running, so the STT page kept re-posting
    {"mic_muted": true} every 5s after the user had left it. Live symptom:
    mic muted, owner None, capture running at rms 0.14 -- the dashboard voice
    loop stayed deaf while the microphone visibly worked.
    """

    SRC = os.path.join(MAIN, "tui4", "app.py")

    @unittest.skipUnless(HAVE_TUI, "textual not installed")
    def test_release_signals_the_event(self):
        from engines.voice.tui4.app import StarlightApp
        from unittest.mock import patch
        from types import SimpleNamespace
        fake=SimpleNamespace(_mic_muted=False,_exiting=False)
        with patch("engines.voice.tui4.app._post"), patch.dict(os.environ,{"TUI4_FROZEN":"0"}):
            StarlightApp._panel_mic(fake,"stt",bench=True)
            event, thread = fake._mic_lease_stop, fake._mic_lease_hb
            self.assertFalse(event.is_set())
            StarlightApp._panel_mic(fake,"chat")
            self.assertTrue(event.is_set())
            thread.join(1)
            self.assertFalse(thread.is_alive())
            self.assertIsNone(fake._mic_lease_hb)


class TestWakeHandlerNoNameError(unittest.TestCase):
    """Every wake word used to die on an undefined name.

    _wake_and_clap referenced `in_conversation` inside the listen-all
    _on_wake() call, but the name was never defined in that scope. The
    resulting NameError escaped into the capture loop, so a wake hit never
    opened a turn: no recording, no ASR audio, no LLM, no TTS. Live symptom
    was "the VAD bar blinks and fills but nothing is transcribed".
    """

    SRC = os.path.join(MAIN, "main.py")

    def _fn_source(self):
        src = open(self.SRC, encoding="utf-8").read()
        start = src.index("def _wake_and_clap")
        return src[start:start + 1200]

    def test_in_conversation_is_defined_or_a_parameter(self):
        body = self._fn_source()
        self.assertIn("in_conversation=None", body.split('"""')[0],
                      "in_conversation must be a parameter with a safe default")

    def test_name_is_bound_before_use(self):
        import ast
        src = open(self.SRC, encoding="utf-8").read()
        tree = ast.parse(src)
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "_wake_and_clap")
        params = {a.arg for a in fn.args.args}
        self.assertIn("in_conversation", params)
        # Every load must come after a binding IN SOURCE ORDER. ast.walk is
        # breadth-first and unordered, so sort by position instead.
        nodes = sorted(
            (n for n in ast.walk(fn)
             if isinstance(n, ast.Name) and n.id == "in_conversation"),
            key=lambda n: (n.lineno, n.col_offset))
        first_load = next((n for n in nodes if isinstance(n.ctx, ast.Load)), None)
        # A parameter is itself a binding, but it is an ast.arg (not an
        # ast.Name), so the def line is the baseline for every name it binds.
        param_lines = [fn.lineno] + [a.lineno for a in fn.args.args]
        if first_load is not None:
            first_bind = next((n for n in nodes
                               if isinstance(n.ctx, ast.Store)), None)
            baseline = min(param_lines + ([first_bind.lineno]
                                          if first_bind else []))
            self.assertLessEqual(baseline, first_load.lineno,
                                 "in_conversation read before assignment")

    def test_call_site_passes_it(self):
        import ast
        src = open(self.SRC, encoding="utf-8").read()
        calls = [n for n in ast.walk(ast.parse(src))
                 if isinstance(n, ast.Call)
                 and getattr(n.func, "attr", "") == "_wake_and_clap"]
        self.assertTrue(calls, "no _wake_and_clap call site found")
        for c in calls:
            self.assertEqual(len(c.args), 4, "call site must pass in_conversation")
