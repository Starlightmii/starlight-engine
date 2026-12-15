"""Barge-in per-utterance guard regression tests (2026-10-18).

Root cause these lock down: interrupting her mid-reply opens a NEW turn
without going through _on_wake, and the barge-in handler reset semantic_vad,
vad and backchannel but NOT the ASR liveness guards. The new turn therefore
inherited the PREVIOUS turn's _speech_start_ts (seen live: 13.0s old) and
_heard_speech=True. One second after the interrupt the liveness guard in the
capture loop saw "13s of speech, no partial yet", declared the live stream
dead, restarted starlight-asr.service mid-turn, and the batch retry came back
"Connection refused (Errno 111)" -> empty transcript -> WakeMiss.

Live evidence (16:24:06, voice loop PID 1616670):
    [PIPELINE] Barge-in: cut TTS, now listening to user
    EVENT: ASRTimeout {"speech_s": 13.0, "had_partial": false}
    [ASR-WATCHDOG] issued restart of starlight-asr.service
    [ASR] service batch transcribe failed: <urlopen error [Errno 111] ...>
    EVENT: WakeMiss {"transcript": ""}

These tests are source-level on purpose: the guards are only meaningful in
the live loop, and a real barge-in needs a playing TTS + speaking user.
"""
import ast
import os
import unittest

MAIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "main.py")

# Reset in _on_wake (main.py ~951-954); barge-in must mirror all of them.
GUARDS = (
    "_heard_speech",
    "_attention_lapsed",
    "_speech_start_ts",
    "_asr_timed_out",
)


def _load_tree_and_source():
    with open(MAIN, encoding="utf-8") as fh:
        src = fh.read()
    return src, ast.parse(src)


def _find_fn(src, tree, marker):
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef):
            body = ast.get_source_segment(src, fn) or ""
            if marker in body:
                return fn
    return None


class TestBargeInResetsTurnGuards(unittest.TestCase):
    def setUp(self):
        self.src, self.tree = _load_tree_and_source()

    def test_bargein_handler_found(self):
        fn = _find_fn(self.src, self.tree, "Barge-in: cut TTS")
        self.assertIsNotNone(fn, "barge-in handler (log marker) not found")

    def test_bargein_resets_all_asr_liveness_guards(self):
        fn = _find_fn(self.src, self.tree, "Barge-in: cut TTS")
        self.assertIsNotNone(fn)
        assigned = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if (isinstance(tgt, ast.Attribute)
                            and isinstance(tgt.value, ast.Name)
                            and tgt.value.id == "self"):
                        assigned.add(tgt.attr)
        for guard in GUARDS:
            self.assertIn(
                guard, assigned,
                f"barge-in must re-arm self.{guard} (mirror _on_wake)")

    def test_on_wake_still_resets_the_same_guards(self):
        """Parity check: if _on_wake ever drops a guard, barge-in should too."""
        fn = _find_fn(self.src, self.tree, "fresh per-utterance guard")
        self.assertIsNotNone(fn, "_on_wake marker text not found")
        assigned = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if (isinstance(tgt, ast.Attribute)
                            and isinstance(tgt.value, ast.Name)
                            and tgt.value.id == "self"):
                        assigned.add(tgt.attr)
        for guard in GUARDS:
            self.assertIn(guard, assigned)

    def test_both_recording_start_sites_are_covered(self):
        """Every cmd_buf.start() site must sit in a guard-resetting handler."""
        starts = [n for n in ast.walk(self.tree)
                  if isinstance(n, ast.Call)
                  and isinstance(n.func, ast.Attribute)
                  and n.func.attr == "start"
                  and isinstance(n.func.value, ast.Attribute)
                  and n.func.value.attr == "cmd_buf"]
        self.assertGreaterEqual(len(starts), 2,
                                "expected _on_wake + barge-in recording sites")
        for fn in ast.walk(self.tree):
            if not isinstance(fn, ast.FunctionDef):
                continue
            if not any(isinstance(n, ast.Call)
                       and isinstance(n.func, ast.Attribute)
                       and n.func.attr == "start"
                       and isinstance(n.func.value, ast.Attribute)
                       and n.func.value.attr == "cmd_buf"
                       for n in ast.walk(fn)):
                continue
            assigned = set()
            for node in ast.walk(fn):
                if isinstance(node, ast.Assign):
                    for tgt in node.targets:
                        if (isinstance(tgt, ast.Attribute)
                                and isinstance(tgt.value, ast.Name)
                                and tgt.value.id == "self"):
                            assigned.add(tgt.attr)
            missing = [g for g in GUARDS if g not in assigned]
            if missing and fn.name != "_on_wake":
                # _on_wake sets them via a helper? It sets them inline; the
                # only allowed exception is a delegation wrapper.
                self.fail(f"{fn.name} starts a recording but does not reset "
                          f"{missing}")


if __name__ == "__main__":
    unittest.main()
