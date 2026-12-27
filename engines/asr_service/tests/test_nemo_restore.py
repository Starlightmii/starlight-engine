"""Model restore fixtures use a tiny in-memory checkpoint and no GPU."""
import io
from pathlib import Path
import tarfile

import pytest

from asr_service.nemo_restore import restore_model

WEIGHTS = b"PK\x03\x04fake checkpoint" * 8192


def archive(path, extra=None, *, compressed=False):
    with tarfile.open(path, "w:gz" if compressed else "w:") as tar:
        for name, raw in [("./model_config.yaml", b"a: b"), ("./tokenizer.model", b"BPE"),
                          ("./model_weights.ckpt", WEIGHTS)] + (extra or []):
            info = tarfile.TarInfo(name)
            if raw is None:
                info.type = tarfile.SYMTYPE
                info.linkname = "tokenizer.model"
                tar.addfile(info)
            else:
                info.size = len(raw)
                tar.addfile(info, io.BytesIO(raw))
    return path


class Connector:
    model_extracted_dir = None

    @staticmethod
    def _load_state_dict_from_disk(source, map_location):
        assert map_location == "cpu" and source.seekable()
        source.seek(-9, io.SEEK_END)
        assert source.read(128) == WEIGHTS[-9:]
        source.seek(0)
        chunk = bytearray(1024)
        assert source.readinto(chunk) == 1024
        assert chunk == WEIGHTS[:1024]
        return source.read()


class Loader:
    @staticmethod
    def restore_from(path, map_location, save_restore_connector=None):
        assert map_location == "cpu"
        if not save_restore_connector:
            return "standard"
        folder = Path(save_restore_connector.model_extracted_dir)
        assert sorted(x.name for x in folder.iterdir()) == ["model_config.yaml", "tokenizer.model"]
        assert (folder / "tokenizer.model").read_bytes() == b"BPE"
        ckpt = folder / "model_weights.ckpt"
        assert not ckpt.exists()
        return folder, save_restore_connector._load_state_dict_from_disk(ckpt)


def test_direct_restore_uses_seekable_member_and_cleans_metadata(tmp_path):
    folder, data = restore_model(Loader, archive(tmp_path/"model.nemo"), connector_class=Connector)
    assert data == WEIGHTS[1024:] and not folder.exists()


@pytest.mark.parametrize("entry", [("../escape", b"x"), ("/unsafe", b"x"), ("./link", None),
                                   ("./model_weights.ckpt", b"bad")])
def test_unsafe_members_are_never_extracted(tmp_path, entry):
    path = archive(tmp_path/"model.nemo", [entry])
    with pytest.raises(ValueError, match="unsafe"):
        restore_model(Loader, path, connector_class=Connector)


def test_compressed_unsupported_and_opt_out_keep_existing_loader(tmp_path, monkeypatch):
    path = archive(tmp_path/"model.nemo", compressed=True)
    assert restore_model(Loader, path, connector_class=Connector) == "standard"
    path = archive(tmp_path/"model.nemo")
    assert restore_model(Loader, path, connector_class=object) == "standard"
    monkeypatch.setenv("STARLIGHT_ASR_DIRECT_RESTORE", "0")
    assert restore_model(Loader, path, connector_class=Connector) == "standard"


def test_safe_nested_layout_uses_standard_loader_but_cannot_hide_links(tmp_path):
    extra = [("tokenizers/english.model", b"data")]
    path = archive(tmp_path / "unfamiliar.nemo", extra)
    assert restore_model(Loader, path, connector_class=Connector) == "standard"
    unsafe = archive(tmp_path / "unsafe.nemo", extra + [("an/alias", None)])
    with pytest.raises(ValueError, match="unsafe"):
        restore_model(Loader, unsafe, connector_class=Connector)
