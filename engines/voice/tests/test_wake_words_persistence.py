"""Wake-word settings are atomic partial-persona updates, using temp files."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

VOICE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VOICE))
import atomic_preferences as A
import wake_words as W


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "STATE_FILE", str(tmp_path / "wake.json"))
    monkeypatch.setattr(W, "_runtime", {})
    monkeypatch.delenv(W.ENV_KEY, raising=False)


def test_editing_one_persona_preserves_other_and_survives_restart():
    W.set_wake_words({"moonlight": ["hello moon"], "zero_two": ["hello zero"]})
    changed = W.set_wake_words({"moonlight": ["new moon"]})
    assert changed == {"moonlight": ["new moon"], "zero_two": ["hello zero"]}
    W.reset_wake_words()
    assert W.match("hello zero, hi") == "zero_two"
    assert W.match("new moon, hi") == "moonlight"
    assert W.match("hello moon") is None
    assert stat.S_IMODE(Path(W.STATE_FILE).stat().st_mode) == 0o600


def test_first_persona_edit_preserves_other_default_words():
    W.set_wake_words({"moonlight": ["computer"]})
    assert W.get_wake_words()["zero_two"] == W.DEFAULTS["zero_two"]


def test_saved_words_beat_environment_in_fresh_interpreter(monkeypatch):
    monkeypatch.setenv(W.ENV_KEY, json.dumps({"moonlight": ["old env"]}))
    W.set_wake_words({"moonlight": ["new saved"]})
    W.reset_wake_words()
    assert W.get_wake_words()["moonlight"] == ["new saved"]
    script = ("import wake_words as w,sys,json; w.STATE_FILE=sys.argv[1]; "
              "print(json.dumps(w.get_wake_words()))")
    result = subprocess.run([sys.executable, "-c", script, W.STATE_FILE],
                            env={**os.environ, "PYTHONPATH": str(VOICE)},
                            text=True, capture_output=True, check=True)
    assert json.loads(result.stdout)["moonlight"] == ["new saved"]


def test_failed_save_preserves_runtime_override_and_disk(monkeypatch):
    W.set_wake_words({"moonlight": ["saved"]})
    before = Path(W.STATE_FILE).read_bytes()
    W.set_wake_words({"moonlight": ["transient"]}, persist=False)
    def fail(*args, **kwargs):
        raise A.StorageError("simulated write failure")
    monkeypatch.setattr(W, "update_json", fail)
    with pytest.raises(A.StorageError):
        W.set_wake_words({"moonlight": ["failed"]})
    assert W.get_wake_words()["moonlight"] == ["transient"]
    assert Path(W.STATE_FILE).read_bytes() == before


def test_atomic_replace_failure_preserves_active_vocabulary(monkeypatch):
    W.set_wake_words({"moonlight": ["saved"]})
    before = Path(W.STATE_FILE).read_bytes()
    def fail(*args, **kwargs):
        raise OSError("simulated full disk")
    monkeypatch.setattr(A.os, "replace", fail)
    with pytest.raises(A.StorageError):
        W.set_wake_words({"moonlight": ["failed"]})
    assert W.get_wake_words()["moonlight"] == ["saved"]
    assert Path(W.STATE_FILE).read_bytes() == before


def test_external_saved_update_is_observed_without_restart():
    W.set_wake_words({"moonlight": ["first"]})
    A.update_json(W.STATE_FILE, lambda d: {**d, "moonlight": ["external"]})
    assert W.get_wake_words()["moonlight"] == ["external"]


def test_transient_override_never_writes():
    W.set_wake_words({"moonlight": ["temporary"]}, persist=False)
    assert W.match("temporary") == "moonlight"
    assert not Path(W.STATE_FILE).exists()
    W.reset_wake_words()
    assert W.get_wake_words() == W.DEFAULTS


def test_invalid_persist_type_does_not_mutate_or_write():
    with pytest.raises(ValueError):
        W.set_wake_words({"moonlight": ["hello"]}, persist="false")
    assert W._runtime == {}
    assert not Path(W.STATE_FILE).exists()
