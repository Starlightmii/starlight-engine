"""CPU-only quantized ONNX sentence embedder for hybrid memory.

Uses the INT8 ``bge-small-en-v1.5`` ONNX export (384 dims) with a single
CPU execution provider and one intra-op thread. Nothing is ever placed on the
GPU: the embedder adds no VRAM to the local voice stack. The model and
tokenizer are loaded lazily on first use and kept for the process lifetime.

Environment:
  STARLIGHT_EMBED_MODEL_DIR  override model directory
  STARLIGHT_EMBED_DISABLE=1  force FTS-only mode (no model loading)
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

log = logging.getLogger("moonlight.embeddings")

MODEL_DIRNAME = "bge-small-en-v1.5-int8"
MODEL_FILE = "model_quantized.onnx"
TOKENIZER_FILE = "tokenizer.json"
DIM = 384
MAX_TOKENS = 256

_LOCK = threading.RLock()
_EMBEDDER = None


def model_dir() -> Path:
    override = os.getenv("STARLIGHT_EMBED_MODEL_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    root = os.getenv("XDG_DATA_HOME", "").strip()
    base = Path(root) if root and Path(root).is_absolute() else Path.home() / ".local/share"
    return base / "starlight-engine" / "models" / MODEL_DIRNAME


def disabled() -> bool:
    return os.getenv("STARLIGHT_EMBED_DISABLE", "").strip().lower() in ("1", "true", "yes", "on")


def available() -> bool:
    if disabled():
        return False
    folder = model_dir()
    return (folder / MODEL_FILE).is_file() and (folder / TOKENIZER_FILE).is_file()


class OnnxEmbedder:
    """Thread-safe CLS-pooled, L2-normalized embedder."""

    def __init__(self, folder: Path | None = None) -> None:
        self.folder = Path(folder) if folder is not None else model_dir()
        self._session = None
        self._tokenizer = None
        self._input_names: set[str] = set()
        self._lock = threading.RLock()
        self._failed = False

    def load(self) -> bool:
        with self._lock:
            if self._session is not None:
                return True
            if self._failed:
                return False
            model_file = self.folder / MODEL_FILE
            tok_file = self.folder / TOKENIZER_FILE
            if not model_file.is_file() or not tok_file.is_file():
                self._failed = True
                return False
            try:
                import onnxruntime as ort
                from tokenizers import Tokenizer

                options = ort.SessionOptions()
                options.intra_op_num_threads = 1
                options.inter_op_num_threads = 1
                options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                session = ort.InferenceSession(
                    str(model_file), sess_options=options,
                    providers=["CPUExecutionProvider"],
                )
                tokenizer = Tokenizer.from_file(str(tok_file))
                self._session = session
                self._tokenizer = tokenizer
                self._input_names = {i.name for i in session.get_inputs()}
                return True
            except Exception as exc:  # missing runtime, corrupt file, etc.
                self._failed = True
                log.warning("[EMBED] model unavailable (%s); hybrid memory uses FTS only",
                            type(exc).__name__)
                return False

    def encode(self, text: str) -> list[float] | None:
        text = str(text or "").strip()
        if not text:
            return None
        if not self.load():
            return None
        try:
            import numpy as np

            with self._lock:
                encoding = self._tokenizer.encode(text)
                ids = list(encoding.ids[:MAX_TOKENS])
                if not ids:
                    return None
                attention = [1] * len(ids)
                feeds = {
                    "input_ids": np.asarray([ids], dtype=np.int64),
                    "attention_mask": np.asarray([attention], dtype=np.int64),
                    "token_type_ids": np.zeros((1, len(ids)), dtype=np.int64),
                }
                filtered = {k: v for k, v in feeds.items() if k in self._input_names}
                output = self._session.run(None, filtered)[0]
            # bge-small uses CLS pooling, then L2 normalization.
            vector = np.asarray(output[0, 0], dtype=np.float32)
            norm = float(np.linalg.norm(vector))
            if not norm or norm != norm:
                return None
            return (vector / norm).astype(np.float32).tolist()
        except Exception as exc:
            log.warning("[EMBED] encode failed (%s)", type(exc).__name__)
            return None


def _embedder() -> OnnxEmbedder:
    global _EMBEDDER
    with _LOCK:
        if _EMBEDDER is None:
            _EMBEDDER = OnnxEmbedder()
        return _EMBEDDER


def embed(text: str) -> list[float] | None:
    """Return a normalized 384-d embedding, or None when unavailable."""
    if disabled():
        return None
    return _embedder().encode(text)


def embed_many(texts: list[str]) -> list[list[float] | None]:
    return [embed(text) for text in texts]


def warmup() -> bool:
    """Load the model once off the hot path."""
    if disabled() or not available():
        return False
    return embed("warmup memory embedding") is not None


def status() -> dict:
    with _LOCK:
        loaded = bool(_EMBEDDER is not None and _EMBEDDER._session is not None)
    return {
        "available": available(),
        "disabled": disabled(),
        "loaded": loaded,
        "dim": DIM,
        "model_dir": str(model_dir()),
    }


def reset_for_tests() -> None:
    global _EMBEDDER
    with _LOCK:
        _EMBEDDER = None
