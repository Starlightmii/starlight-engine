"""Avoid rewriting the entire Parakeet checkpoint on every service start.

Our Unified .nemo is an uncompressed tar with a single PyTorch checkpoint.
Its regular members are seekable. NeMo needs paths for the configuration and
tokenizer, but its weights-only state loader accepts an open file. Leave
all model construction, device placement, weight validation and canaries in
the existing engine. Other formats use NeMo's standard restore code.
"""
from contextlib import ExitStack
import logging
import os
from pathlib import Path, PurePosixPath
import shutil
import tarfile
import tempfile

log = logging.getLogger("asr_service.restore")
_CHECKPOINT = "model_weights.ckpt"
_METADATA_LIMIT = 16 << 20


def _members(archive):
    """Accept only the simple single-model layout. Never extract links or paths."""
    files = {}
    metadata_bytes = 0
    standard_layout = False
    for item in archive:
        if item.isdir() and item.name in (".", "./"):
            continue
        name = PurePosixPath(item.name)
        if (name.is_absolute() or ".." in name.parts or "\\" in item.name
                or name.name in ("", ".", "..") or not (item.isreg() or item.isdir())
                or item.issparse() or str(name) in files or item.size < 0):
            raise ValueError("Unsupported or unsafe member in ASR model archive")
        # NeMo also supports multi-folder checkpoints. Leave safe unfamiliar
        # layouts to its normal loader, after validating all remaining members.
        if item.isdir() or len(name.parts) != 1 or item.size == 0:
            standard_layout = True
        if name.name != _CHECKPOINT:
            metadata_bytes += item.size
        if len(files) >= 64 or metadata_bytes > _METADATA_LIMIT:
            standard_layout = True
        files[str(name)] = item
    if standard_layout or _CHECKPOINT not in files or "model_config.yaml" not in files:
        return None
    return files


def restore_model(model_class, path, *, connector_class=None):
    """Restore a flat .nemo archive with no on-disk copy of the weight member."""
    path = os.path.abspath(os.fspath(path))
    if os.getenv("STARLIGHT_ASR_DIRECT_RESTORE", "1") != "1" or not path.endswith(".nemo"):
        return model_class.restore_from(path, map_location="cpu")
    if connector_class is None:
        from nemo.core.connectors.save_restore_connector import SaveRestoreConnector
        connector_class = SaveRestoreConnector
    if (not hasattr(connector_class, "model_extracted_dir")
            or not hasattr(connector_class, "_load_state_dict_from_disk")):
        return model_class.restore_from(path, map_location="cpu")
    with ExitStack() as stack:
        try:
            archive = stack.enter_context(tarfile.open(path, mode="r:"))
        except tarfile.ReadError:
            # Compressed .nemo files cannot provide cheap random access.
            return model_class.restore_from(path, map_location="cpu")
        members = _members(archive)
        if members is None:
            return model_class.restore_from(path, map_location="cpu")
        weights = members.pop(_CHECKPOINT)
        if weights.offset_data + weights.size > os.fstat(archive.fileobj.fileno()).st_size:
            raise ValueError("Incomplete ASR model archive")
        with archive.extractfile(weights) as stream:
            if not stream.seekable() or stream.read(4) != b"PK\x03\x04":
                return model_class.restore_from(path, map_location="cpu")
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="asr-config-")))
        for name, info in members.items():
            with archive.extractfile(info) as src, (folder / name).open("xb") as dest:
                shutil.copyfileobj(src, dest)

        class ArchiveConnector(connector_class):
            def _load_state_dict_from_disk(self, model_weights, map_location="cpu"):
                if Path(model_weights) != folder / _CHECKPOINT:
                    raise ValueError("Unexpected ASR checkpoint path")
                # Reuse NeMo's torch.load(..., weights_only=True). The bounded
                # tar member stream implements read/readinto/seek/tell.
                with archive.extractfile(weights) as source:
                    return super()._load_state_dict_from_disk(source, map_location=map_location)

        connector = ArchiveConnector()
        connector.model_extracted_dir = str(folder)
        log.info("Direct checkpoint read (%d bytes), extracted only %d bytes of metadata",
                 weights.size, sum(i.size for i in members.values()))
        try:
            return model_class.restore_from(path, map_location="cpu", save_restore_connector=connector)
        finally:
            connector.model_extracted_dir = None
