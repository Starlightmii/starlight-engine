"""Editable wake words + the ASR wake gate (voice loop).

The wake word here is data, not an audio model: FireRed decides
speech/silence, ASR transcribes, and the transcript is matched against
these words. These tests pin the contract the user asked for — rename her
without touching engine source, and no wake word means no reply.
"""
import os
import sys

import pytest

_VOICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.abspath(_VOICE_DIR))

import wake_words  # noqa: E402


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(wake_words, "STATE_FILE", str(tmp_path / "wake.json"))
    monkeypatch.delenv(wake_words.ENV_KEY, raising=False)
    wake_words.reset_wake_words()
    yield
    wake_words.reset_wake_words()


def test_defaults_answer_to_moonlight_and_zero_two():
    words = wake_words.get_wake_words()
    assert wake_words.match("hey moonlight what's the time") == "moonlight"
    assert wake_words.match("zero two, play something") == "zero_two"
    assert wake_words.contains_wake_word("moonlight") is True
    assert wake_words.contains_wake_word("what's the weather") is False


def test_match_is_script_and_case_insensitive():
    assert wake_words.match("MoonLight, hi") == "moonlight"
    assert wake_words.match("ZERO TWO hello") == "zero_two"


def test_strip_removes_every_repeat_and_reports_persona():
    text, persona = wake_words.strip_wake_words(
        "zero two zero two what's the time")
    assert persona == "zero_two"
    assert "zero" not in text.lower()
    assert "what's the time" in text
    # a pure name-call strips to nothing — that's the wake-only ping
    text2, persona2 = wake_words.strip_wake_words("moonlight moonlight")
    assert persona2 == "moonlight" and text2 == ""


def test_user_can_rename_the_wake_word():
    """The whole point: no engine-source edit to rename her."""
    wake_words.set_wake_words({"moonlight": ["hey starlight"],
                               "zero_two": ["hey rabbit"]})
    assert wake_words.match("hey starlight, what's the time") == "moonlight"
    assert wake_words.match("moonlight") is None, "old word must stop working"
    assert wake_words.match("hey rabbit hello") == "zero_two"
    # ...and it survives a fresh registry read (persisted)
    wake_words.reset_wake_words()
    assert wake_words.match("hey starlight, what's the time") == "moonlight"


def test_malformed_maps_are_refused():
    """A typo must fail at the write, not silently deafen the next turn."""
    for bad in ({}, {"moonlight": []}, {"moonlight": ""}, {"": ["x"]},
                {"moonlight": [None]}, "moonlight", ["moonlight"],
                {"moonlight": {"a": 1}}):
        with pytest.raises(ValueError):
            wake_words.set_wake_words(bad)


def test_longest_word_wins():
    """An edited word that contains another must not be shadowed."""
    wake_words.set_wake_words({"moonlight": ["moon", "moon moonlight"]})
    assert wake_words.match("moon moonlight hey") == "moonlight"
    assert wake_words.match("moon, hi") == "moonlight"


def test_state_file_round_trip():
    wake_words.set_wake_words({"moonlight": ["computer"]})
    on_disk = wake_words.get_wake_words()
    assert on_disk["moonlight"] == ["computer"]
    # a corrupt state file must not take her deaf — fall back to defaults
    with open(wake_words.STATE_FILE, "w") as f:
        f.write("{not json")
    wake_words.reset_wake_words()
    assert wake_words.get_wake_words() == wake_words.DEFAULTS


def test_asr_digit_spelling_of_zero_two_matches_after_fixup():
    """Measured live 2026-10-18: ASR wrote '0 to like listen 0 to 2' for
    'zero two, ...' and the whole turn was dropped as a wake miss ("no wake
    word in transcript — dropping"). fix_asr_mishears runs before the wake
    gate, so digit forms must land on the same persona."""
    from voice_loop import fix_asr_mishears
    fixed = fix_asr_mishears("0 to like listen 0 to 2")
    assert "Zero Two" in fixed
    assert wake_words.match(fixed) == "zero_two"
    # ...and ordinary numbers must survive untouched
    assert fix_asr_mishears("set timer 2 to 3") == "set timer 2 to 3"