"""Configuration for the ASR service — env vars + defaults.

All values are read once at import. Nothing here imports torch/nemo/web.
"""
import os
from dataclasses import dataclass, field
from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "assets"
# engines/asr_service/config.py -> repo root is two levels up
REPO_ROOT = Path(__file__).resolve().parents[2]


def _f(name, default):
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


def _i(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return int(default)


def _b(name, default):
    return os.environ.get(name, "1" if default else "0").lower() not in ("0", "false", "no", "off")


@dataclass(frozen=True)
class Config:
    # server
    host: str = os.environ.get("ASR_SERVICE_HOST", "127.0.0.1")
    port: int = _i("ASR_SERVICE_PORT", 8780)
    log_level: str = os.environ.get("ASR_LOG_LEVEL", "info")

    # engine selection: "granite" (native C++ transcribe.cpp + GGML, 0 MiB VRAM)
    # or "parakeet" (legacy PyTorch/NeMo GPU engine).
    engine: str = os.environ.get("ASR_ENGINE", "granite").strip().lower()
    granite_bin: str = os.environ.get(
        "ASR_GRANITE_BIN",
        str(Path.home() / ".local/share/starlight-asr/bin/transcribe-cli"),
    )
    granite_model: str = os.environ.get(
        "ASR_GRANITE_MODEL",
        str(Path.home() / ".local/share/starlight-asr/models/granite-speech-5.0-470m-turboctc-Q4_K_M.gguf"),
    )
    granite_partial_every_s: float = _f("ASR_GRANITE_PARTIAL_EVERY_S", 0.8)

    # model (legacy Parakeet)
    model_path: str = os.environ.get(
        "ASR_MODEL_PATH",
        "/opt/starlight-venvs/models/parakeet-unified-en-0.6b/parakeet-unified-en-0.6b.nemo",
    )
    # P2-4: peak process VRAM measured 1302 MiB (flush default: torch peak
    # reserved 1248 + ~54 overhead; samples always 1302) -> 1302 + 150 = 1452.
    # CUDA-graph mode peaks ~1406+54; give it ASR_MIN_FREE_MIB=1556 explicitly.
    min_free_mib: int = _i("ASR_MIN_FREE_MIB", 1452)
    vram_wait_s: int = _i("ASR_VRAM_WAIT_S", 600)
    # float16 matches the legacy server and all Stage 0 baselines (~1.3 GiB VRAM)
    compute_dtype: str = os.environ.get("ASR_COMPUTE_DTYPE", "float16")

    # streaming preset (seconds). Default = NVIDIA 0.56 s preset (L5.6/C0.16/R0.40).
    # P1-4 sweep (pankaj-20s, 5 paced runs each): this default keeps WER 0%
    # (provisional draft ref); 5.6/0.08/0.24 is ~240 ms faster on first partial
    # but WER 14%; left 3.2 / 2.0 give same latency as default with WER 18.6%/20.9%.
    # See docs/asr/P1.md. Do not shrink left context without fixture evidence.
    left_context_s: float = _f("ASR_LEFT_CONTEXT_S", 5.6)
    chunk_s: float = _f("ASR_CHUNK_S", 0.16)
    right_context_s: float = _f("ASR_RIGHT_CONTEXT_S", 0.40)
    # flush = streaming finalize (default, 37-48 ms). offline = full-context
    # transcribe pass; evaluated but rejected in P1-3 (p95 443 ms cold / 167 p50,
    # WER 18.6% vs 0% on pankaj-20s draft ref). See docs/asr/P1.md.
    finalizer: str = os.environ.get("ASR_FINALIZER", "flush")  # flush|offline
    sample_rate: int = 16000

    # queues / limits
    file_queue_max: int = _i("ASR_FILE_QUEUE_MAX", 2)
    max_streams: int = _i("ASR_MAX_STREAMS", 1)
    file_request_timeout_s: float = _f("ASR_FILE_TIMEOUT_S", 60.0)
    max_audio_s: float = _f("ASR_MAX_AUDIO_S", 120.0)
    max_upload_mib: float = _f("ASR_MAX_UPLOAD_MIB", 25.0)

    # websocket session timeouts
    # Reader/decoder split (2026-10-18): the reader task ONLY receives and
    # enqueues, so the server keeps servicing ping/pong/close frames while the
    # model decodes. The queue is bounded; when full the OLDEST frame is
    # dropped (fresh audio beats complete audio) and counted in /health.
    stream_queue_frames: int = _i("ASR_STREAM_QUEUE_FRAMES", 50)     # 50 x 100 ms = 5 s
    stream_coalesce_frames: int = _i("ASR_STREAM_COALESCE_FRAMES", 4)  # catch-up batch
    no_audio_commit_s: float = _f("ASR_NO_AUDIO_COMMIT_S", 10.0)
    max_utterance_s: float = _f("ASR_MAX_UTTERANCE_S", 30.0)
    session_idle_s: float = _f("ASR_SESSION_IDLE_S", 120.0)
    backlog_warn_s: float = _f("ASR_BACKLOG_WARN_S", 2.0)
    backlog_overflow_s: float = _f("ASR_BACKLOG_OVERFLOW_S", 6.0)

    # canary / warmup
    canary_wav: Path = field(default_factory=lambda: ASSETS / "canary.wav")
    canary_text: Path = field(default_factory=lambda: ASSETS / "canary.txt")
    warmup_s: float = _f("ASR_WARMUP_S", 2.0)

    # LocalAgreement-2: hold each partial token back until it repeats across
    # two consecutive hypotheses, so committed text stops rewording itself.
    # ON by default; set ASR_LOCAL_AGREEMENT=0 for the old boundary split.
    local_agreement: bool = _b("ASR_LOCAL_AGREEMENT", True)

    # boost vocabulary (P2 wires the decoder side; config is read now so the
    # health payload can report intent without lying about support)
    default_vocabulary: tuple = (
        "Starlight", "Moonlight", "Parakeet", "Nemotron", "Python", "PyTorch",
        "CUDA", "Linux", "ASR", "VAD", "LLM", "GPT SoVITS", "llama",
    )
    max_vocabulary: int = 100

    # P2-2: GPU-PB boosting tree wiring (installed fields: GreedyBatchedRNNTInferConfig
    # .boosting_tree / .boosting_tree_alpha -> GPUBoostingTreeModel.from_config).
    # Default OFF and alpha NOT chosen (0.0) until fixtures exist.
    boosting_enabled: bool = _b("ASR_BOOSTING", False)
    boosting_alpha: float = _f("ASR_BOOSTING_ALPHA", 0.0)
    # Step 6d: a file is easier to review than a giant env var, and keeps the
    # CAPITALIZED-only rule visible next to the list. ASR_BOOSTING_PHRASES
    # still wins when set, so an override stays possible.
    keyphrases_file: Path = Path(os.environ.get(
        "ASR_KEYPHRASES_FILE", str(REPO_ROOT / "config" / "asr_keyphrases.txt")))
    boosting_phrases: tuple = tuple(
        p.strip() for p in os.environ.get(
            "ASR_BOOSTING_PHRASES",
            ",".join(("Starlight", "Moonlight", "Parakeet", "Nemotron", "Python",
                      "PyTorch", "CUDA", "Linux", "ASR", "VAD", "LLM",
                      "GPT SoVITS", "llama")),
        ).split(",") if p.strip()
    )
    # File overrides the built-in list when it exists and parses.
    boosting_phrases_from_file: tuple = tuple(
        line.strip() for line in keyphrases_file.read_text(
            encoding="utf-8", errors="replace").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ) if keyphrases_file.is_file() else ()


    # P2-1: the checkpoint's decoding config ships use_cuda_graph_decoder=false.
    # Keep that default; the knob exists so the report can be verified and the
    # full_graph path measured without editing the model config.
    cuda_graph_decoder: bool = _b("ASR_CUDA_GRAPH_DECODER", False)

    debug_capture: bool = _b("ASR_DEBUG_CAPTURE", False)
    timing_log: bool = _b("ASR_TIMING_LOG", True)

    @property
    def feature_stride_s(self) -> float:
        return 0.01  # 10 ms window stride (model_config.yaml)

    @property
    def encoder_frame_s(self) -> float:
        return 0.08  # stride 10 ms x subsampling 8


CFG = Config()


def effective_boosting_phrases(cfg) -> tuple:
    """File-loaded phrases win over the built-in/env list (step 6d)."""
    return tuple(getattr(cfg, "boosting_phrases_from_file", ())
                 or getattr(cfg, "boosting_phrases", ()))
