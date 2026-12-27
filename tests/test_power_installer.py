"""Exercise full-install templates and power guards without running services."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
import io
import shutil
import sys
import tarfile

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def load_script(name, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = spec_from_file_location(name.replace("-", "_"), SCRIPTS / (name + ".py"))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_power_preflight_rejects_root_and_non_mount_before_writes(tmp_path, monkeypatch):
    power = load_script("install_power_modes", monkeypatch)
    for folder in (Path("/"), tmp_path, tmp_path / "missing"):
        with pytest.raises(SystemExit, match="Mount the data disk"):
            power.install_model(folder, tmp_path / "state")
    assert not list(tmp_path.iterdir())


def test_model_archive_is_checked_and_preserved(tmp_path, monkeypatch):
    power = load_script("install_power_modes", monkeypatch)
    volume = tmp_path / "System Data"
    folder = volume / "Models/sherpa-kws"
    folder.mkdir(parents=True)
    marker = folder / "tokens.txt"
    archive = folder / (power.NAME + ".tar.bz2")
    # The mount itself is covered by preflight. Everything else uses real files.
    monkeypatch.setattr(power, "validate_volume", lambda path: path)
    with tarfile.open(archive, "w:bz2") as tar:
        entry = tarfile.TarInfo(power.NAME + "/tokens.txt")
        entry.size = 3
        tar.addfile(entry, io.BytesIO(b"abc"))
    state = tmp_path / "state"
    with pytest.raises(SystemExit, match="Invalid KWS archive"):
        power.install_model(volume, state)
    assert not marker.exists() and not state.exists()
    monkeypatch.setattr(power, "SHA256", power.digest(archive))
    link = power.install_model(volume, state)
    assert link.is_symlink() and link.resolve() == folder
    assert marker.read_bytes() == b"abc"
    assert power.install_model(volume, state) == link
    marker.write_bytes(b"owner")
    with pytest.raises(SystemExit, match="differs"):
        power.install_model(volume, state)
    assert marker.read_bytes() == b"owner"


def test_guard_creation_is_idempotent_and_preserves_other_units(tmp_path, monkeypatch):
    power = load_script("install_power_modes", monkeypatch)
    target = tmp_path / "units"
    calls = []
    monkeypatch.setattr(power.subprocess, "run", lambda args, **kw: calls.append(args))
    power.install_guards(target)
    guards = list(target.glob("*.service.d/*.conf"))
    assert len(guards) == 4
    for file in guards:
        contents = file.read_text()
        assert "ExecCondition=" in contents and "--check-start " in contents
        assert "starlight-voice-loop" not in contents and "ExecStart=" not in contents
    times = [p.stat().st_mtime_ns for p in guards]
    power.install_guards(target)
    assert times == [p.stat().st_mtime_ns for p in guards]
    guards[-1].write_text("# owner\n")
    with pytest.raises(SystemExit, match="preserved"):
        power.install_guards(target)
    assert guards[-1].read_text() == "# owner\n"
    assert calls == [["systemctl", "--user", "daemon-reload"]] * 2


@pytest.fixture
def install(tmp_path, monkeypatch):
    local = load_script("install-local", monkeypatch)
    import install_power_modes
    root = tmp_path / "Voice checkout"
    disk = tmp_path / "Data Storage"
    disk.mkdir()
    config = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    for name, folder in local.UNITS.items():
        dest = root / folder / (name + ".service")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(local.ROOT / folder / dest.name, dest)
    for path in ("chinese-hubert-base", "g2p", "sv"):
        (disk / path).mkdir()
    for path in ("GPT_SoVITS/GPT_weights_v2/qiqi_web-e50.ckpt",
                 "GPT_SoVITS/GPT_weights_v2/hu_tao_web-e50.ckpt",
                 "GPT_SoVITS/SoVITS_weights_v2/qiqi_web_e25_s175.pth",
                 "GPT_SoVITS/SoVITS_weights_v2/hu_tao_web_e25_s475.pth",
                 "qiqi_tts/ref_audio/ref.wav", "mi_tts/ref_audio/ref.wav"):
        (disk / path).parent.mkdir(parents=True, exist_ok=True)
        (disk / path).touch()
    args = ["install-local.py", "--gsv-models", str(disk), "--voice-assets", str(disk)]
    for key in ("asr-python", "tts-python", "voice-python", "llama-server",
                "asr-model", "llm-model"):
        fixture = disk / key
        fixture.touch(mode=0o700)
        args += ["--" + key, str(fixture)]
    monkeypatch.setattr(local, "ROOT", root)
    monkeypatch.setattr(local.os, "getuid", lambda: 1001)
    monkeypatch.setattr(install_power_modes, "validate_volume", lambda v: v)
    monkeypatch.setattr(local, "require_space", lambda *args: None)
    seen = []
    units = {}

    def run(argv, **kwargs):
        seen.append(list(map(str, argv)))
        if argv[0] == "systemd-analyze":
            for item in map(Path, argv[4:]):
                units[item.name] = item.read_text()
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(local.subprocess, "run", run)

    def main(*extra):
        monkeypatch.setattr(sys, "argv", args + list(extra))
        local.main()

    return SimpleNamespace(main=main, disk=disk, root=root, calls=seen, units=units,
                           target=config / "systemd/user")


@pytest.mark.parametrize("draft", [False, True])
def test_render_uses_supplied_paths_and_one_consistent_alias(install, draft):
    args = ["--check", "--power-volume", str(install.disk)]
    if draft:
        path = install.disk / "draft.gguf"
        path.touch()
        args += ["--spark-draft", str(path)]
    install.main(*args)
    assert not install.target.exists() and len(install.calls) == 4
    assert all("systemctl" not in a for a in install.calls)
    assert all("/home/starlight/" not in unit for unit in install.units.values())
    service = install.units["starlight-llm.service"]
    assert f'ExecStart="{install.disk}/llama-server" -m "{install.disk}/llm-model"' in service
    assert "--host 127.0.0.1 --port 8081" in service
    assert "engines/llm/run.sh" not in service
    assert f'"{install.root}/engines/llm/warmup.py"' in service
    assert f'"{install.disk}/voice-python"' in service
    assert ("--spec-type draft-dspark" in service) == draft
    assert ("-md " in service) == draft
    alias = "spark-x2.6-4b" if draft else "starlight-local"
    assert f"--alias {alias}" in service and f"--model {alias}" in service


def test_granite_asr_render_uses_granite_env(install):
    binary = install.disk / "transcribe-cli"
    binary.touch(mode=0o755)
    model = install.disk / "granite.gguf"
    model.touch()
    install.main("--check", "--asr-engine", "granite",
                 "--granite-bin", str(binary), "--granite-model", str(model))
    unit = install.units["starlight-asr.service"]
    assert 'Environment="ASR_ENGINE=granite"' in unit
    assert f'Environment="ASR_GRANITE_BIN={binary}"' in unit
    assert f'Environment="ASR_GRANITE_MODEL={model}"' in unit
    assert "ASR_MODEL_PATH" not in unit
    assert "/home/starlight/" not in unit


def test_existing_owner_unit_prevents_any_install(install):
    install.target.mkdir(parents=True)
    unit = install.target / "starlight-llm.service"
    unit.write_text("# configured by the owner\n")
    with pytest.raises(SystemExit):
        install.main("--power-volume", str(install.disk))
    assert len(install.calls) == 4 and unit.read_text() == "# configured by the owner\n"
    assert len(list(install.target.iterdir())) == 1


def test_explicit_power_volume_precedes_fresh_install_activation(install):
    install.main("--power-volume", str(install.disk))
    assert install.calls[4] == [str(install.disk / "voice-python"),
                                str(install.root / "scripts/install_power_modes.py"),
                                "--volume", str(install.disk)]
    assert install.calls[-1][:3] == ["systemctl", "--user", "start"]
    assert len(list(install.target.glob("*.service"))) == 5
