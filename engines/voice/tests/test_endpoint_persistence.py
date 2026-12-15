"""Endpoint persistence, live reads and failures; no ASR/TTS requests."""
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
import live_asr as ASR
import tts_endpoints as TTS


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for module in (ASR, TTS):
        monkeypatch.setattr(module, "STATE_FILE", tmp_path / (module.__name__ + ".json"))
        monkeypatch.setattr(module, "_runtime", {})
        for name in module._ENV_KEYS.values():
            monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("module,kwargs,envkey,envvalue,field,expected", [
    (ASR, {"backend": "service"}, "ASR_BACKEND", "legacy", "backend", "service"),
    (TTS, {"port": "9911"}, "TTS_PORT", "9880", "port", "9911"),
])
def test_saved_value_wins_over_environment_across_restart(
        module, kwargs, envkey, envvalue, field, expected, monkeypatch):
    monkeypatch.setenv(envkey, envvalue)
    setter = module.set_asr_config if module is ASR else module.set_tts_config
    setter(**kwargs)
    module._runtime.clear()
    getname = "get_asr_config" if module is ASR else "get_tts_config"
    assert getattr(module, getname)()[field] == expected
    code = ("import importlib,json,sys; m=importlib.import_module(sys.argv[1]);"
            "m.STATE_FILE=sys.argv[2]; print(json.dumps(getattr(m,sys.argv[3])()))")
    result = subprocess.run([sys.executable, "-c", code, module.__name__,
                             str(module.STATE_FILE), getname],
                            env={**os.environ, "PYTHONPATH": str(VOICE)},
                            text=True, capture_output=True, check=True)
    assert json.loads(result.stdout)[field] == expected
    assert stat.S_IMODE(Path(module.STATE_FILE).stat().st_mode) == 0o600


@pytest.mark.parametrize("module", [ASR, TTS])
def test_external_saved_change_is_visible_without_restart(module):
    setter = module.set_asr_config if module is ASR else module.set_tts_config
    getter = module.get_asr_config if module is ASR else module.get_tts_config
    kwargs = {"backend": "service"} if module is ASR else {"port": "9911"}
    setter(**kwargs)
    key, value = ("backend", "legacy") if module is ASR else ("port", "9922")
    A.update_json(module.STATE_FILE, lambda d: {**d, key: value})
    assert getter()[key] == value


@pytest.mark.parametrize("module", [ASR, TTS])
def test_getter_reads_exactly_one_coherent_file_snapshot(module, monkeypatch):
    calls = []
    def snapshot():
        calls.append(True)
        if module is ASR:
            return {"backend": "legacy", "service_http": "http://asr-a:8780",
                    "service_ws": "ws://asr-a:8780/v1/asr/stream",
                    "legacy_ws": "ws://asr-b:8765/ws"}
        return {"backend": "gsv_lite", "host": "tts-a", "port": "9911"}
    monkeypatch.setattr(module, "_read_state_file", snapshot)
    cfg = module.get_asr_config() if module is ASR else module.get_tts_config()
    assert len(calls) == 1
    if module is ASR:
        assert cfg["effective_ws"] == "ws://asr-b:8765/ws"
        assert cfg["effective_http"] is None
    else:
        assert cfg["base_url"] == "http://tts-a:9911"


@pytest.mark.parametrize("module", [ASR, TTS])
def test_failed_persistence_does_not_mutate_runtime_or_prior_file(module, monkeypatch):
    setter = module.set_asr_config if module is ASR else module.set_tts_config
    setter(**({"backend": "service"} if module is ASR else {"port": "9911"}))
    before = Path(module.STATE_FILE).read_bytes()
    cache = dict(module._runtime)
    def fail(*args, **kwargs):
        raise A.StorageError("simulated write failure")
    monkeypatch.setattr(module, "update_json", fail)
    with pytest.raises(A.StorageError):
        setter(**({"backend": "legacy"} if module is ASR else {"port": "9922"}))
    assert module._runtime == cache
    assert Path(module.STATE_FILE).read_bytes() == before


def test_tts_same_port_backend_preserves_custom_endpoint():
    TTS.set_tts_config(host="tts-box", port="9911")
    result = TTS.set_tts_config(backend="gpt_sovits")
    assert result["backend"] == "gpt_sovits"
    assert result["base_url"] == "http://tts-box:9911"
    assert result["port_matches_backend"] is False


def test_reset_is_durable_and_overrides_stale_environment(monkeypatch):
    monkeypatch.setenv("TTS_PORT", "9999")
    TTS.set_tts_config(port="9911")
    result = TTS.reset_tts_config()
    TTS._runtime.clear()
    assert result["port"] == TTS.DEFAULT_PORT
    assert TTS.get_tts_config()["port"] == TTS.DEFAULT_PORT


def test_reset_failure_preserves_runtime_and_file(monkeypatch):
    TTS.set_tts_config(port="9911")
    before = Path(TTS.STATE_FILE).read_bytes()
    cache = dict(TTS._runtime)
    def fail(*args, **kwargs):
        raise A.StorageError("simulated write failure")
    monkeypatch.setattr(TTS, "update_json", fail)
    with pytest.raises(A.StorageError):
        TTS.reset_tts_config()
    assert TTS._runtime == cache
    assert Path(TTS.STATE_FILE).read_bytes() == before


def test_clear_cache_only_preserves_saved_endpoint():
    TTS.set_tts_config(port="9911")
    before = Path(TTS.STATE_FILE).read_bytes()
    assert TTS.reset_tts_config(clear_file=False)["port"] == "9911"
    assert TTS._runtime == {}
    assert Path(TTS.STATE_FILE).read_bytes() == before


@pytest.mark.parametrize("module,kwargs", [
    (ASR, {"backend": True}),
    (ASR, {"service_http": "http://user:secret@example.com"}),
    (ASR, {"service_http": "http://"}),
    (ASR, {"legacy_ws": "ws://host:0/ws"}),
    (ASR, {"service_ws": "ws://host/x?secret=x"}),
    (TTS, {"host": "http://host"}),
    (TTS, {"host": "host:9911"}),
    (TTS, {"host": "x@host"}),
    (TTS, {"port": True}),
    (TTS, {"port": "0"}),
    (TTS, {"port": "65536"}),
    (TTS, {"backend": "unknown"}),
])
def test_invalid_fields_do_not_write_or_mutate(module, kwargs):
    setter = module.set_asr_config if module is ASR else module.set_tts_config
    with pytest.raises(ValueError):
        setter(**kwargs)
    assert module._runtime == {}
    assert not Path(module.STATE_FILE).exists()


def test_ipv6_tts_url_is_well_formed():
    assert TTS.set_tts_config(host="::1")["base_url"] == "http://[::1]:9880"


@pytest.mark.parametrize("module", [ASR, TTS])
def test_corrupt_state_is_reported_and_preserved(module):
    path = Path(module.STATE_FILE)
    path.write_text("{corrupt")
    setter = module.set_asr_config if module is ASR else module.set_tts_config
    with pytest.raises(A.StorageError):
        setter(**({"backend": "legacy"} if module is ASR else {"port": "9911"}))
    assert path.read_text() == "{corrupt"
    assert module._runtime == {}
