"""Registry tests — personas + workers (voices.yaml / persona.py).

Run: cd /home/starlight/Projects/starlight && python3 -m pytest engines/voice/test_persona.py -v
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from persona import (  # noqa: E402
    load_personas, load_workers, worker_pocket_voice, worker_supervisor,
    workers_by_supervisor, voice_for, pocket_ref,
)


def test_personas():
    p = load_personas()
    assert set(p.keys()) == {"moonlight", "mi", "zero_two"}
    assert voice_for("moonlight") == "qiqi"
    assert voice_for("mi") == "mi"
    assert voice_for("zero_two") == "zero_two"
    # pocket refs resolve
    assert pocket_ref("mi")[0] == "builtin"
    assert pocket_ref("qiqi" if False else "moonlight")[0] == "ref_wav"


def test_workers_all_26():
    w = load_workers()
    assert len(w) == 26
    # every worker has required fields
    for name, cfg in w.items():
        assert "pocket_voice" in cfg, f"{name} missing pocket_voice"
        assert "supervisor" in cfg, f"{name} missing supervisor"
        assert "role" in cfg, f"{name} missing role"


def test_worker_lookups():
    assert worker_pocket_voice("cosette") == "cosette"
    assert worker_supervisor("alba") == "zero_two"
    assert worker_supervisor("javert") == "moonlight"
    assert worker_supervisor("lola") == "moonlight"  # re-pooled after Mi chose anna
    assert worker_pocket_voice("nonexistent") is None


def test_workers_by_supervisor():
    ml = workers_by_supervisor("moonlight")
    zt = workers_by_supervisor("zero_two")
    assert "cosette" in ml and "javert" in ml
    assert "marius" in zt and "giovanni" in zt
    assert len(ml) + len(zt) == 26  # lola re-pooled under moonlight after Mi chose anna


def test_every_worker_is_real_pocket_voice():
    sys.path.insert(0, "/opt/starlight-venvs/pocket-tts-env/lib/python3.11/site-packages")
    from pocket_tts.utils.utils import _ORIGINS_OF_PREDEFINED_VOICES
    for name, cfg in load_workers().items():
        assert cfg["pocket_voice"] in _ORIGINS_OF_PREDEFINED_VOICES, \
            f"{name}: {cfg['pocket_voice']} is not a real Pocket voice"
