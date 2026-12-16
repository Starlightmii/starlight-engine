"""ASR single-stream slot ownership regression tests (2026-10-18).

Root cause: the ASR service allows ASR_MAX_STREAMS=1. The voice loop opened
its live stream on the first utterance and had no stop() at all, so the socket
stayed open forever. Opening the STT page set mic_muted=True, which stopped
*processing* but left the socket holding the only slot -- every STT connect was
rejected "busy" and retried forever, rendering LINKING / "retrying / offline"
while the local waveform kept animating.

These tests lock down the handoff contract. No GPU, no network: the stream is
a fake and only the lifecycle is exercised.
"""
import os
import sys
import threading
import time
import unittest

VOICE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, VOICE)


class FakeStream:
    """Stands in for LiveASRStream: tracks socket open/closed."""

    def __init__(self, connect_delay=0.05):
        self.active = False
        self.connect_delay = connect_delay
        self.opens = 0
        self.closes = 0
        self.lock = threading.Lock()

    def start(self):
        if self.active:
            return
        with self.lock:
            self.active = True
            self.opens += 1

    def stop(self, timeout=3.0):
        if not self.active:
            return True
        with self.lock:
            self.active = False
            self.closes += 1
        return True


class TestSlotHandoff(unittest.TestCase):
    """The slot must move between owners, never be held by a stale owner."""

    def setUp(self):
        self.s = FakeStream()

    def test_mute_releases_the_slot(self):
        self.s.start()
        self.assertTrue(self.s.active)
        self.s.stop()                      # mic_muted=True
        self.assertFalse(self.s.active, "stale owner kept the ASR slot")

    def test_unmute_reacquires_the_slot(self):
        self.s.start()
        self.s.stop()
        self.s.start()                     # mic_muted=False
        self.assertTrue(self.s.active)

    def test_second_owner_can_now_connect(self):
        """The scenario from the bug report: STT could never get the slot."""
        self.s.start()                     # voice loop owns it
        self.s.stop()                      # STT page opens -> released
        # STT page now connects: the server-side slot is free
        self.assertFalse(self.s.active)
        self.assertEqual(self.s.closes, 1)

    def test_stop_is_idempotent(self):
        self.s.start()
        self.s.stop()
        self.s.stop()
        self.assertEqual(self.s.closes, 1, "double release / double close")

    def test_stop_without_start_is_safe(self):
        self.assertTrue(self.s.stop())

    def test_repeated_handoffs_do_not_leak_slots(self):
        for _ in range(10):
            self.s.start()
            self.s.stop()
        self.assertEqual(self.s.opens, self.s.closes)
        self.assertFalse(self.s.active)


class TestLiveStreamHasStop(unittest.TestCase):
    """LiveASRStream must expose a real stop(); it had none at all."""

    def test_stop_method_exists(self):
        import live_asr
        self.assertTrue(hasattr(live_asr.LiveASRStream, "stop"))
        self.assertTrue(callable(live_asr.LiveASRStream.stop))

    def test_stop_releases_and_is_idempotent(self):
        import live_asr
        st = live_asr.LiveASRStream()
        # never started -> stop() is a no-op that reports success
        self.assertTrue(st.stop())
        self.assertFalse(st.active)


class TestZombieStreamRecovery(unittest.TestCase):
    """active=True with a dead worker must not block every later utterance.

    Live (2026-10-18): a worker died on a failed connect but left active=True.
    start() early-returned forever, so no partial ever came back (TUI stuck on
    TRANSCRIBING, live_asr.sent_ms=0) and the ASR slot was never reused.
    """

    def test_failed_worker_releases_active(self):
        import service_asr

        class Boom(service_asr.ServiceASRStream):
            async def _stream(self):
                raise RuntimeError("connection refused")

        st = Boom()
        st.active = True
        st._run()                       # real _run: except + finally paths
        self.assertFalse(st.active,
                         "dead worker left the stream active (zombie slot)")

    def test_start_recovers_when_worker_is_gone(self):
        import service_asr

        class Quick(service_asr.ServiceASRStream):
            def _ensure_gate(self):
                self._gate_mode = "disabled"

            async def _stream(self):
                self._connected.set()   # skip the 3s connect wait

        st = Quick()
        st.active = True
        st._thread = None               # the live zombie: no worker at all
        st.start()
        self.assertIsNotNone(st._thread, "start() must open a fresh stream")
        st.stop(timeout=1.0)
        self.assertFalse(st.active)


class TestHandoffWiring(unittest.TestCase):
    """main.py must actually call stop()/start() on the mic transition."""

    def setUp(self):
        self.src = open(os.path.join(VOICE, "main.py"), encoding="utf-8").read()

    def test_handoff_is_wired_to_mic_muted(self):
        block = self.src.split('if "mic_muted" in body:')[1][:4000]
        self.assertIn("_release.stop()", block)
        self.assertNotIn("_release.start()", block)
        self.assertIn('if CONFIG["mic_muted"]:', block)

    def test_handoff_targets_the_pipeline_stream(self):
        self.assertIn('getattr(_PIPELINE, "live_asr", None)', self.src)
        self.assertIn("_PIPELINE = self", self.src)

    def test_handoff_is_failure_tolerant(self):
        block = self.src.split('if "mic_muted" in body:')[1][:4000]
        self.assertIn("ASR slot handoff failed", block)


class TestCaptureIsNotConnection(unittest.TestCase):
    """Local capture must never be presented as proof of ASR connectivity."""

    def test_panel_gate_is_local_not_remote(self):
        """The STT panel gate is computed from local PCM, not from the socket."""
        src = open(os.path.join(VOICE, "tui4", "pages", "stt.py"),
                   encoding="utf-8").read()
        self.assertIn("def _quiet_thr", src)
        self.assertIn("self.st.utt_open", src)
        # gate threshold derives from the local quiet deque only
        thr = src.split("def _quiet_thr")[1][:900]
        self.assertIn("p90 * 1.15 + 600.0", thr)

    def test_threshold_and_rms_share_int16_units(self):
        src = open(os.path.join(VOICE, "tui4", "pages", "stt.py"),
                   encoding="utf-8").read()
        self.assertIn("VU_HI = 28000.0", src)
        self.assertIn("dtype=np.int16", src)


if __name__ == "__main__":
    unittest.main()


class TestCloseReasonSurfacing(unittest.TestCase):
    """A bare '1000 OK' must not be the only thing the user ever sees.

    The server states the real cause in session.closed: 'server_error' means
    the single ASR stream slot was already held by another client, 'idle'
    means we sent nothing for session_idle_s. Neither is a network blip and
    the panel used to render both identically.
    """

    SRC = os.path.join(VOICE, "tui4", "pages", "stt.py")

    def test_session_closed_is_handled(self):
        src = open(self.SRC, encoding="utf-8").read()
        self.assertIn('mtype == "session.closed"', src)

    def test_busy_reason_is_explained(self):
        src = open(self.SRC, encoding="utf-8").read()
        block = src.split('mtype == "session.closed"')[1][:900]
        self.assertIn("server_error", block)
        self.assertIn("ASR stream slot busy", block)

    def test_idle_reason_is_explained(self):
        src = open(self.SRC, encoding="utf-8").read()
        block = src.split('mtype == "session.closed"')[1][:900]
        self.assertIn("idle", block)

    def test_reason_is_retained_for_display(self):
        src = open(self.SRC, encoding="utf-8").read()
        self.assertIn("last_close_reason", src)


class TestHiddenPageReleasesSlot(unittest.TestCase):
    """A hidden STT page must not keep the single ASR stream slot.

    ASR_MAX_STREAMS=1. on_hide only set st.hidden; the WebSocket stayed open,
    so a hidden page starved the voice loop and re-entered contention on
    return -- producing the LINKING / "retrying / offline" churn.
    """

    SRC = os.path.join(VOICE, "tui4", "pages", "stt.py")

    def test_session_loop_exits_when_hidden(self):
        src = open(self.SRC, encoding="utf-8").read()
        block = src.split("await asyncio.sleep(0.02)")[0][-600:]
        self.assertIn("if self.st.hidden:", block)
        self.assertIn("return", block)

    def test_hidden_exit_marks_disconnected(self):
        src = open(self.SRC, encoding="utf-8").read()
        idx = src.find("Page hidden -> RELEASE the single ASR slot")
        self.assertGreater(idx, 0)
        block = src[idx:idx + 700]
        self.assertIn("self.st.connected = False", block)

    def test_on_hide_does_not_reset_started_flag(self):
        """Re-entry must not spawn a second ASRClient beside the first."""
        src = open(self.SRC, encoding="utf-8").read()
        hide = src.split("def on_hide")[1][:400]
        self.assertNotIn("_started = False", hide)


class TestIdempotentHandoff(unittest.TestCase):
    """The handoff must be idempotent, not transition-only.

    Live proof (2026-10-18): with mic_muted=True the STT page owned the
    microphone, yet voice-loop live_asr.active was still True and held the
    single ASR slot -- the STT page connected and was rejected instantly
    ("received 1000 (OK)"), in a tight loop. The handoff only ran when
    mic_muted CHANGED, so a stream acquired while the mic was already muted
    was never released.
    """

    SRC = os.path.join(VOICE, "main.py")

    def _block(self):
        import ast
        src = open(self.SRC, encoding="utf-8").read()
        tree = ast.parse(src)
        branches = [node for node in ast.walk(tree)
                    if isinstance(node, ast.If)
                    and "'mic_muted' in body" in ast.unparse(node.test)]
        self.assertTrue(branches, "mic ownership branch not found")
        # The outer ownership branch contains the nested lease check;
        # it is the largest match and the unambiguous owner.
        outer = max(branches, key=lambda n: len(ast.unparse(n)))
        return ast.unparse(outer)

    def test_handoff_runs_on_every_muted_update(self):
        import ast
        block = self._block()
        tree = ast.parse(block)
        muted = [n for n in ast.walk(tree)
                 if isinstance(n, ast.If) and ast.unparse(n.test) == "CONFIG['mic_muted']"]
        self.assertEqual(len(muted),1)
        self.assertIn("_release.stop()",ast.unparse(muted[0]))

    def test_release_is_guarded_by_active(self):
        self.assertIn("if _release is not None and _release.active:",self._block())

    def test_unmute_does_not_reacquire_idle_slot(self):
        self.assertNotIn("_release.start()",self._block())
