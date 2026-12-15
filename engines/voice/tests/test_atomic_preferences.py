"""Durable preference tests use temporary paths, never production settings."""
import ast
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest

VOICE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VOICE))
sys.path.insert(0, str(VOICE.parents[1]))
import atomic_preferences as A
import persona_preference as P


def test_atomic_create_and_private_legacy_replacement(tmp_path):
    path = tmp_path / "prefs.json"
    assert A.read_json(path) == {}
    path.write_text('{"kept":1}')
    path.chmod(0o644)
    assert A.update_json(path, lambda d: {**d, "enabled": False}) == {"kept": 1, "enabled": False}
    assert A.read_json(path) == {"kept": 1, "enabled": False}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "directory"])
def test_unsafe_destination_rejected_without_touching_target(tmp_path, kind):
    target = tmp_path / "target"
    target.write_text('{"safe":true}')
    path = tmp_path / "prefs.json"
    if kind == "symlink":
        path.symlink_to(target)
    elif kind == "hardlink":
        os.link(target, path)
    else:
        path.mkdir()
    with pytest.raises(A.StorageError):
        A.update_json(path, lambda d: {"unsafe": True})
    assert target.read_text() == '{"safe":true}'


@pytest.mark.parametrize("raw", ["", "[]", "{broken", '"text"'])
def test_corrupt_existing_file_is_not_reset(tmp_path, raw):
    path = tmp_path / "prefs.json"
    path.write_text(raw)
    with pytest.raises(A.StorageError):
        A.update_json(path, lambda d: {"enabled": True})
    assert path.read_text() == raw


def test_bounded_file_read_and_write(tmp_path):
    path = tmp_path / "prefs.json"
    path.write_text(" " * (A.MAX_BYTES + 1))
    with pytest.raises(A.StorageError):
        A.read_json(path)
    path.unlink()
    with pytest.raises(ValueError):
        A.update_json(path, lambda d: {"large": "x" * A.MAX_BYTES})
    assert not path.exists()


def test_failed_replace_preserves_previous_file(tmp_path, monkeypatch):
    path = tmp_path / "prefs.json"
    A.update_json(path, lambda d: {"before": True})
    original = path.read_bytes()
    def fail(*args, **kwargs):
        raise OSError("simulated replace failure")
    monkeypatch.setattr(A.os, "replace", fail)
    with pytest.raises(A.StorageError) as caught:
        A.update_json(path, lambda d: {"after": True})
    assert not caught.value.committed
    assert path.read_bytes() == original
    assert not list(tmp_path.glob("*.tmp"))


def test_post_commit_sync_failure_is_explicit(tmp_path, monkeypatch):
    path = tmp_path / "prefs.json"
    original_fsync = A.os.fsync
    def fsync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("simulated durability failure")
        return original_fsync(fd)
    monkeypatch.setattr(A.os, "fsync", fsync)
    with pytest.raises(A.StorageError) as caught:
        A.update_json(path, lambda d: {"committed": True})
    assert caught.value.committed
    assert A.read_json(path) == {"committed": True}


def test_concurrent_updates_preserve_every_key(tmp_path):
    path = tmp_path / "prefs.json"
    def update(number):
        A.update_json(path, lambda d: {**d, str(number): number})
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(update, range(24)))
    assert A.read_json(path) == {str(n): n for n in range(24)}


def test_interprocess_updates_are_serialized(tmp_path):
    path = tmp_path / "prefs.json"
    code = """import sys
from atomic_preferences import update_json
for number in range(8):
    update_json(sys.argv[1], lambda d: {**d, sys.argv[2]+str(number): number})
"""
    env = {**os.environ, "PYTHONPATH": str(VOICE)}
    processes = [subprocess.Popen([sys.executable, "-c", code, str(path), prefix],
                                 env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                 for prefix in ("a", "b")]
    for process in processes:
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == 0, stderr.decode()
        assert stdout == b""
    assert len(A.read_json(path)) == 16


def test_noncooperating_writer_is_not_overwritten(tmp_path):
    path = tmp_path / "prefs.json"
    path.write_text('{"old":true}')
    def mutate(current):
        path.write_text('{"external":true}')
        return {"mine": True}
    with pytest.raises(A.StorageError, match="changed before commit"):
        A.update_json(path, mutate)
    assert A.read_json(path) == {"external": True}


def test_persona_setter_roundtrip_and_restart(tmp_path):
    path = tmp_path / "persona.json"
    assert P.set_preferred_persona("zero_two", path) == "zero_two"
    assert P.preferred_persona(path) == "zero_two"
    env = {**os.environ, "PYTHONPATH": str(VOICE)}
    result = subprocess.run([sys.executable, "-c",
        "import sys; from persona_preference import preferred_persona; print(preferred_persona(sys.argv[1]))",
        str(path)], env=env, text=True, capture_output=True, check=True)
    assert result.stdout.strip() == "zero_two"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("value", [None, True, 1, "", "Zero Two", "other", {}])
def test_invalid_persona_does_not_create_preference_directory(tmp_path, value):
    path = tmp_path / "missing" / "persona.json"
    with pytest.raises(ValueError):
        P.set_preferred_persona(value, path)
    assert not path.parent.exists()


def test_persona_legacy_setup_fallback_and_metadata(tmp_path):
    path = tmp_path / "persona.json"
    path.with_name("setup.json").write_text('{"voice":"zero_two"}')
    assert P.preferred_persona(path) == "zero_two"
    path.write_text('{"persona":"zero_two","retained":7}')
    P.set_preferred_persona("moonlight", path)
    assert json.loads(path.read_text())["retained"] == 7
    assert P.preferred_persona(path) == "moonlight"


def test_persona_engine_saves_before_local_switch_and_preserves_failure(tmp_path, monkeypatch):
    from engines.voice.tui4 import persona as UI
    monkeypatch.setattr(UI, "PERSIST", str(tmp_path / "persona.json"))
    engine = UI.PersonaEngine()
    notified = []
    monkeypatch.setattr(engine, "_push_engine", lambda key: notified.append(key))
    assert engine.set("zero") is True
    assert P.preferred_persona(UI.PERSIST) == "zero_two"
    assert engine.current.key == "zero_two" and notified == ["zero_two"]
    def fail(*args, **kwargs):
        raise OSError("simulated full disk")
    monkeypatch.setattr(UI, "set_preferred_persona", fail)
    with pytest.raises(OSError):
        engine.set("moonlight")
    assert engine.current.key == "zero_two"
    assert P.preferred_persona(UI.PERSIST) == "zero_two"
    assert notified == ["zero_two"]


def test_chat_persona_worker_reports_persistence_failure():
    source = VOICE / "tui4/pages/chat.py"
    tree = ast.parse(source.read_text())
    node = next(n for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == "_persona_worker")
    node.decorator_list = []
    def fail(*args, **kwargs):
        raise A.StorageError("simulated", committed=True)
    namespace = {"PERSONA": SimpleNamespace(set=fail), "Text": str}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])),
                 str(source), "exec"), namespace)
    messages = []
    obj = SimpleNamespace(_append=messages.append,
        app=SimpleNamespace(call_from_thread=lambda fn, value: fn(value)))
    namespace["_persona_worker"](obj, "zero_two")
    assert len(messages) == 1 and "unconfirmed" in messages[0]
