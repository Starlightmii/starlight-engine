"""LocalAgreement-2 stabilisation for streaming ASR partials.

The rule under test: a partial token is committed only once the SAME token
sequence appears in TWO CONSECUTIVE streaming hypotheses; everything after the
agreed prefix stays provisional.

Run:  /opt/starlight-venvs/moonlight-v2/bin/python -m pytest \
        engines/voice/tests/test_local_agreement.py -v
"""
import os
import sys

_ENGINES_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..")
sys.path.insert(0, os.path.abspath(_ENGINES_DIR))

from asr_service.protocol import LocalAgreement, split_committed_provisional  # noqa: E402


def run(hypotheses, enabled=True):
    """Feed a sequence of decoded hypotheses through one utterance state."""
    la = LocalAgreement(enabled)
    return [la.update(text) for text in hypotheses]


# ------------------------------------------------------- the reported bug

def test_rewording_is_not_shown_backwards():
    """fourty -> forty -> fourteen: no token is committed until it repeats."""
    out = run(["fourty", "forty", "fourteen"])
    assert out[0] == ("", "fourty")
    assert out[1] == ("", "forty")
    # "fourteen" differs from "forty", so nothing at all is committed.
    assert out[2] == ("", "fourteen")


def test_stable_word_commits_on_second_sighting():
    out = run(["turn", "turn on", "turn on the lights"])
    assert out[0] == ("", "turn")
    assert out[1] == ("turn", "on")
    assert out[2] == ("turn on", "the lights")


# --------------------------------------------------------- committed text

def test_committed_is_append_only_across_a_long_utterance():
    hyps = ["", "he", "hello", "hello there", "hello there my",
            "hello there my name", "hello there my name is",
            "hello there my name is starlight", "hello there my name is starlight"]
    prev = ""
    for committed, _ in run(hyps):
        assert committed.startswith(prev), f"committed shrank: {prev!r} -> {committed!r}"
        prev = committed
    # The trailing token is still held back: no boundary follows "starlight",
    # so it could still grow to "starlighty". The final transcript does not go
    # through this path (it comes from ENGINE.finalize), so nothing is lost.
    assert prev == "hello there my name is"
    assert run(hyps)[-1] == ("hello there my name is", "starlight")


def test_provisional_plus_committed_reconstructs_the_hypothesis():
    for text in ["turn", "turn on the assis", "turn on the assistant."]:
        committed, provisional = run(["turn on", text])[-1]
        assert f"{committed} {provisional}".strip() == text


def test_rewrite_after_agreement_rewinds_to_the_disputed_token():
    out = run(["turn on the", "turn on the lights", "turn on the light"])
    assert out[1] == ("turn on the", "lights")
    # "lights" -> "light" breaks agreement, so only the agreed prefix commits.
    assert out[2] == ("turn on the", "light")


# ------------------------------------------------------------- edge cases

def test_growing_trailing_token_is_never_committed():
    """A token with no boundary after it may still grow ("assis" -> "assistant")."""
    out = run(["turn on the assis", "turn on the assis", "turn on the assistant"])
    assert out[1] == ("turn on the", "assis")
    assert out[2] == ("turn on the", "assistant")


def test_trailing_token_commits_once_a_boundary_arrives():
    out = run(["turn on the assis", "turn on the assis "])
    assert out[1] == ("turn on the assis", "")


def test_empty_and_whitespace_hypotheses():
    assert run(["", "  ", "hi"]) == [("", ""), ("", ""), ("", "hi")]


def test_whitespace_is_normalised():
    out = run(["turn  on", "turn  on the"])
    assert out[1] == ("turn on", "the")


def test_state_is_per_utterance_not_shared():
    la = LocalAgreement()
    la.update("turn on the")
    la.reset()
    assert la.update("turn on the") == ("", "turn on the")


def test_two_utterances_do_not_leak_state():
    a, b = LocalAgreement(), LocalAgreement()
    a.update("hello")
    assert b.update("hello") == ("", "hello")


# ------------------------------------------------------------- the switch

def test_disabled_falls_back_to_the_boundary_split():
    hyps = ["turn on the assis", "turn on the assis", "turn on the assistant"]
    got = run(hyps, enabled=False)
    want = [split_committed_provisional(t) for t in hyps]
    assert got == want
    # The old split commits "assis" on the very first hypothesis; under
    # LocalAgreement-2 it takes two consecutive agreements, and even then the
    # unbounded trailing token stays provisional.
    assert want[0] == ("turn on the", "assis")
    assert run(hyps) == [("", "turn on the assis"),
                         ("turn on the", "assis"),
                         ("turn on the", "assistant")]


def test_config_default_is_on_and_env_can_turn_it_off():
    import subprocess
    import textwrap

    script = textwrap.dedent("""
        import sys
        sys.path.insert(0, %r)
        from asr_service.config import Config
        print(Config().local_agreement)
    """ % os.path.abspath(_ENGINES_DIR))
    env = {k: v for k, v in os.environ.items() if k != "ASR_LOCAL_AGREEMENT"}
    cases = [(None, True), ("1", True), ("true", True), ("on", True),
             ("0", False), ("false", False), ("no", False), ("off", False),
             ("garbage", True)]
    for value, want in cases:
        env.update({} if value is None else {"ASR_LOCAL_AGREEMENT": value})
        got = subprocess.run(
            [sys.executable, "-c", script], env=env, capture_output=True, text=True)
        assert got.returncode == 0, got.stderr
        assert got.stdout.strip() == ("True" if want else "False"), (
            f"ASR_LOCAL_AGREEMENT={value!r} -> {got.stdout.strip()!r}")
