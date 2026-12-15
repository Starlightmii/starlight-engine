"""Saved LLM selections must not silently fall back or lose another writer's edit."""
import json
from pathlib import Path
import subprocess
import sys

import pytest
import atomic_preferences
import llm_endpoints as endpoints


@pytest.fixture
def state(monkeypatch, tmp_path):
    path = tmp_path / "llm.json"
    monkeypatch.setattr(endpoints, "STATE_FILE", str(path))
    monkeypatch.setattr(endpoints, "_runtime", {})
    for name in endpoints._ENV_KEYS.values():
        monkeypatch.delenv(name, raising=False)
    return path


@pytest.mark.parametrize("invalid", ["{broken", "[]", '{"cloud_model": false}', '{"router_url":"not-a-url"}'])
def test_damaged_saved_state_is_not_replaced_by_plausible_defaults(state, invalid):
    state.write_text(invalid)
    with pytest.raises((ValueError, OSError)):
        endpoints.get_llm_config()
    assert state.read_text() == invalid


def test_failed_durable_write_does_not_publish_runtime_choice(state, monkeypatch):
    endpoints.set_llm_config(cloud_model="old-model")
    old = state.read_bytes()
    runtime = dict(endpoints._runtime)
    def fail(*args, **kwargs):
        raise atomic_preferences.StorageError("synthetic write failure")
    monkeypatch.setattr(atomic_preferences, "update_json", fail)
    with pytest.raises(OSError):
        endpoints.set_llm_config(cloud_model="new-model")
    assert state.read_bytes() == old and endpoints._runtime == runtime


def test_simultaneous_process_updates_keep_both_independent_fields(state):
    endpoints.set_llm_config(cloud_model="cloud-old", local_model="local-old")
    source = str(Path(__file__).resolve().parents[1])
    code = '''import json,os,sys,time
sys.path.insert(0,sys.argv[1])
import llm_endpoints
llm_endpoints.STATE_FILE=sys.argv[2]
original=os.fsync
def slower(fd):
    time.sleep(.06)
    return original(fd)
os.fsync=slower
llm_endpoints.set_llm_config(**json.loads(sys.argv[3]))
'''
    children = [subprocess.Popen([sys.executable, "-c", code, source, str(state), json.dumps(change)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                for change in ({"cloud_model": "cloud-new"}, {"local_model": "local-new"})]
    for child in children:
        stdout, stderr = child.communicate(timeout=8)
        assert child.returncode == 0, (stdout, stderr)
    current = endpoints.get_llm_config()
    assert current["cloud_model"] == "cloud-new"
    assert current["local_model"] == "local-new"
    assert state.stat().st_mode & 0o077 == 0


def test_endpoint_change_resets_only_implicit_local_model_selection(state):
    endpoints.set_llm_config(local_url="http://127.0.0.1:8001/v1", local_model="first")
    endpoints.set_llm_config(local_url="http://127.0.0.1:8002/v1")
    assert endpoints.get_llm_config()["local_model"] == "auto"
    endpoints.set_llm_config(local_url="http://127.0.0.1:8003/v1", local_model="explicit")
    assert endpoints.get_llm_config()["local_model"] == "explicit"
