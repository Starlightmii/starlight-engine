"""Step 2(b): the VRAM governor must not drift from the LLM unit.

Bug this pins: vram_budget.py hardcoded KV_BYTES_PER_TOKEN = 12096, the
q4_0 figure, while services/starlight-llm.service actually runs
`-ctk q8_0 -ctv q8_0`. The governor therefore believed it had ~2x more KV
budget than existed and could hand out a ctx that cannot fit.

The KV type is now parsed out of the unit file, which is the only place it
is set (this llama.cpp build ignores LLAMA_ARG_CTK / LLAMA_ARG_CTV -
measured: env q4_0 and q8_0 both produced 2132 MiB, the f16 default).
"""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                ".."))

import vram_budget as vb   # noqa: E402

UNIT = vb.LLM_UNIT_FILE


def _flags(text):
    """Independent (test-side) parse of -ctk/-ctv, so the test does not just
    call the implementation it is testing."""
    text = "\n".join(line for line in text.splitlines()
                     if not line.lstrip().startswith("#"))
    def grab(flag):
        m = re.search(r"(?<![\w-])" + flag + r"\s+(\S+)", text)
        return m.group(1).rstrip(".,;") if m else None
    return grab("-ctk"), grab("-ctv")


def _unit_flags():
    """Flags the unit actually launches with: its own text, or the
    ExecStart launcher script it delegates to (engines/llm/run.sh)."""
    with open(UNIT, encoding="utf-8") as fh:
        text = fh.read()
    flags = _flags(text)
    if flags == (None, None):
        m = re.search(r"^ExecStart=\s*(\S+)", text, re.M)
        assert m, "unit has no ExecStart to follow"
        launcher = m.group(1)
        if launcher.endswith("/engines/llm/run.sh"):
            launcher = os.path.join(os.path.dirname(os.path.dirname(UNIT)),
                                    "engines", "llm", "run.sh")
        with open(launcher, encoding="utf-8") as fh:
            flags = _flags(fh.read())
    return flags


class TestKvTypeComesFromUnit(unittest.TestCase):
    def test_unit_file_exists_and_is_the_real_one(self):
        self.assertTrue(os.path.isfile(UNIT), f"missing unit file {UNIT}")
        self.assertTrue(UNIT.endswith(os.path.join("services",
                                                   "starlight-llm.service")))

    def test_parses_the_kv_type_the_unit_actually_passes(self):
        want_k, want_v = _unit_flags()
        self.assertIsNotNone(want_k, "unit no longer sets -ctk")
        self.assertIsNotNone(want_v, "unit no longer sets -ctv")
        got_k, got_v = vb.kv_type_from_unit()
        self.assertEqual((got_k, got_v), (want_k, want_v))

    def test_every_type_in_the_unit_is_known_to_the_governor(self):
        k, v = _unit_flags()
        for t in (k, v):
            self.assertIn(t, vb.KV_BYTES_PER_ELEM,
                          f"unit uses KV type {t!r} that vram_budget cannot cost")

    def test_missing_unit_falls_back_and_warns(self):
        self.assertEqual(vb.kv_type_from_unit("/nonexistent/x.service"),
                         ("q8_0", "q8_0"))


class TestKvBytesPerToken(unittest.TestCase):
    def test_q8_0_matches_measured_vram_slope(self):
        # Measured 2026-10-17 on this machine: ctx 16384 -> 1828 MiB,
        # ctx 32768 -> 2206 MiB => +378 MiB / 16384 tokens = 24,215 B/token.
        got = vb.kv_bytes_per_token(k_type="q8_0", v_type="q8_0")
        self.assertLessEqual(abs(got - 24215), 60,
                             f"q8_0 cost {got} B/token, measured ~24215")

    def test_q4_0_is_about_half_of_q8_0(self):
        q4 = vb.kv_bytes_per_token(k_type="q4_0", v_type="q4_0")
        q8 = vb.kv_bytes_per_token(k_type="q8_0", v_type="q8_0")
        self.assertAlmostEqual(q8 / q4, 16 / 9, delta=0.02)

    def test_f16_is_the_most_expensive(self):
        f16 = vb.kv_bytes_per_token(k_type="f16", v_type="f16")
        q8 = vb.kv_bytes_per_token(k_type="q8_0", v_type="q8_0")
        self.assertGreater(f16, q8)
        self.assertAlmostEqual(f16 / q8, 2.0, delta=0.01)

    def test_known_types_never_cost_less_than_the_old_hardcode(self):
        # the old constant was 12096 (q4_0, no overhead); nothing may be
        # priced below the real q4_0 tensor cost or the budget would grow.
        q4 = vb.kv_bytes_per_token(k_type="q4_0", v_type="q4_0")
        self.assertGreater(q4, 12096)

    def test_changing_the_unit_changes_the_price(self):
        """The actual drift guard: swap the KV type, price must follow."""
        import tempfile
        base = vb.kv_bytes_per_token()
        with tempfile.NamedTemporaryFile("w", suffix=".service",
                                         delete=False) as fh:
            fh.write("[Service]\nExecStart=/usr/bin/llama-server \\\n"
                     "  -ctk q4_0 \\\n  -ctv q4_0 \\\n")
            path = fh.name
        try:
            self.assertEqual(vb.kv_type_from_unit(path), ("q4_0", "q4_0"))
            cheaper = vb.kv_bytes_per_token(
                k_type=vb.kv_type_from_unit(path)[0],
                v_type=vb.kv_type_from_unit(path)[1])
            self.assertNotEqual(base, cheaper)
        finally:
            os.unlink(path)

    def test_module_constant_matches_the_unit(self):
        vb.refresh_kv_constant()
        k, v = vb.kv_type_from_unit()
        self.assertEqual(vb.KV_BYTES_PER_TOKEN,
                         vb.kv_bytes_per_token(k_type=k, v_type=v))

    def test_governor_result_is_sane_for_one_voice(self):
        budget = vb._kv_budget_mb(True)
        self.assertGreater(budget, 0)
        ctx = vb._ctx_for(budget, 42, 256)
        self.assertLessEqual(ctx, vb.CTX_BASE)
        self.assertGreaterEqual(ctx, vb.CTX_MIN)


if __name__ == "__main__":
    unittest.main()