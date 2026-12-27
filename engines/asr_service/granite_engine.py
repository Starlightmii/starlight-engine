"""Native C++ Granite STT engine backed by transcribe.cpp (GGML) — zero PyTorch/VRAM.

Drop-in replacement for the Parakeet NeMo Engine (engines/asr_service/engine.py),
exposing the exact same contract consumed by asr_service.server:
  load(), thread_warmup(), health_state(), vram(), recover(),
  transcribe(pcm_f32), new_stream(utt_id), step(st, pcm), finalize(st),
  cancel(st), utterance_timing(st).
"""
from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import threading
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

log = logging.getLogger("asr_service.granite")


def _write_pcm16_wav(pcm_f32: np.ndarray, sample_rate: int = 16000) -> str:
    """Write float32 mono PCM [-1, 1] to a temporary WAV in /dev/shm (RAM) if available."""
    shm_dir = "/dev/shm" if os.path.isdir("/dev/shm") and os.access("/dev/shm", os.W_OK) else None
    fd, path = tempfile.mkstemp(prefix="starlight_granite_", suffix=".wav", dir=shm_dir)
    os.close(fd)
    clipped = np.clip(pcm_f32, -1.0, 1.0)
    pcm16 = (clipped * 32767.0).astype("<i2")
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return path


def _as_float32(pcm) -> np.ndarray:
    """Normalize PCM to float32 [-1, 1].

    The WS decoder feeds int16 frames (the NeMo engine normalizes them
    internally); casting int16 straight to float32 would hand the CLI
    audio amplified ~32768x and clipped to a square wave.
    """
    arr = np.asarray(pcm)
    if arr.dtype == np.int16:
        return arr.astype(np.float32) / 32768.0
    return arr.astype(np.float32, copy=False)


def _parse_transcribe_stdout(stdout: str) -> str:
    """Extract transcribed text from transcribe-cli output."""
    text = ""
    for line in stdout.splitlines():
        s = line.strip()
        if s.startswith("text:"):
            text = s[5:].strip()
    if text:
        text = text.replace("<|nospeech|>", "").strip()
    return text


@dataclass
class GraniteStreamState:
    utterance_id: str
    chunks: list[np.ndarray] = field(default_factory=list)
    samples_total: int = 0
    samples_added: int = 0
    samples_since_partial: int = 0
    last_text: str = ""
    t_first_audio: float | None = None
    t_last_step: float | None = None
    steps: int = 0
    cancelled: bool = False

    @property
    def utt_id(self) -> str:
        # asr_service.server._Utterance reads st.utt_id (the NeMo StreamState
        # name); GraniteStreamState stores it as utterance_id. Alias here so
        # the WS streaming session works unchanged with either engine.
        return self.utterance_id

    @property
    def audio_end_ms(self) -> float:
        return self.samples_total * 1000.0 / 16000.0


class GraniteEngine:
    """Native C++ Granite Speech 5.0 470M TurboCTC engine (transcribe.cpp + GGML)."""

    def __init__(self, cfg, metrics):
        self.cfg = cfg
        self.metrics = metrics
        self.model_name = "granite-speech-5.0-470m-turboctc-Q4_K_M"
        self.device = "cpu"
        self.precision = "q4_k_m"
        self.status = "starting"
        self.degraded = False
        self.last_error: str | None = None
        self.default_dtype_ok = True
        self.model_eval_ok: bool | None = True
        self.cuda_graphs_mode = "no_graphs"
        self.cuda_graphs_info = {"mode": "no_graphs", "reason": "granite-cpp-cpu"}
        self.boosting = {"enabled": False, "reason": "granite-cpp-native"}
        self.canary: dict = {"ok": False, "ms": None, "actual": None}
        self._bin = Path(cfg.granite_bin).expanduser()
        self._model = Path(cfg.granite_model).expanduser()
        self._partial_samples = int(max(0.25, cfg.granite_partial_every_s) * cfg.sample_rate)
        self._lock = threading.Lock()

    def health_state(self) -> str:
        if self.status != "ready":
            return self.status
        return "degraded" if self.degraded else "ready"

    def vram(self) -> dict:
        return {
            "allocated_mib": 0.0,
            "reserved_mib": 0.0,
            "peak_mib": 0.0,
            "device": self.device,
        }

    def _run_cli(self, pcm_f32: np.ndarray, timeout_s: float = 45.0) -> tuple[str, float]:
        if pcm_f32.size == 0:
            return "", 0.0
        wav_path = _write_pcm16_wav(pcm_f32, self.cfg.sample_rate)
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                [str(self._bin), "-m", str(self._model), wav_path],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            ms = (time.monotonic() - t0) * 1000.0
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or "").strip()[-300:]
                raise RuntimeError(f"transcribe-cli exited {proc.returncode}: {err}")
            return _parse_transcribe_stdout(proc.stdout), ms
        finally:
            try:
                os.unlink(wav_path)
            except OSError:
                pass

    def load(self) -> None:
        self.status = "loading"
        if not self._bin.is_file() or not os.access(self._bin, os.X_OK):
            self.status = "error"
            self.last_error = (
                f"Granite binary missing or not executable: {self._bin}. "
                "Run scripts/install_granite_asr.sh to build it locally."
            )
            raise FileNotFoundError(self.last_error)
        if not self._model.is_file():
            self.status = "error"
            self.last_error = (
                f"Granite GGUF model missing: {self._model}. "
                "Run scripts/install_granite_asr.sh to download it."
            )
            raise FileNotFoundError(self.last_error)

        # Warmup / canary verification
        t0 = time.monotonic()
        try:
            if self.cfg.canary_wav.is_file():
                with wave.open(str(self.cfg.canary_wav), "rb") as wf:
                    raw = wf.readframes(wf.getnframes())
                pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
                actual, ms = self._run_cli(pcm, timeout_s=30.0)
                self.canary = {"ok": True, "ms": round(ms, 1), "actual": actual}
            else:
                silence = np.zeros(int(self.cfg.sample_rate * 0.5), dtype=np.float32)
                actual, ms = self._run_cli(silence, timeout_s=30.0)
                self.canary = {"ok": True, "ms": round(ms, 1), "actual": actual}
        except Exception as e:
            self.status = "error"
            self.last_error = f"Granite canary failed: {e}"
            raise

        self.degraded = False
        self.last_error = None
        self.status = "ready"
        log.info(
            "granite-cpp ready: bin=%s model=%s canary_ms=%.1f total_load_ms=%.1f",
            self._bin, self._model, self.canary["ms"], (time.monotonic() - t0) * 1000.0,
        )

    def thread_warmup(self) -> None:
        # mmap binary loads in ~9 ms per invocation; no CUDA kernel cache needed
        return None

    def recover(self) -> bool:
        try:
            ok = self._bin.is_file() and os.access(self._bin, os.X_OK) and self._model.is_file()
            if ok:
                self.degraded = False
                self.last_error = None
                if self.status == "ready":
                    return True
                self.status = "ready"
                return True
            self.status = "error"
            self.last_error = "Granite assets missing at recovery"
            return False
        except Exception:
            return False

    def transcribe(self, pcm_f32: np.ndarray, record: bool = True) -> tuple[str, dict]:
        pcm_f32 = _as_float32(pcm_f32)
        if pcm_f32.ndim > 1:
            pcm_f32 = pcm_f32.mean(axis=-1)
        pcm_f32 = np.ascontiguousarray(pcm_f32, dtype=np.float32)
        with self._lock:
            text, ms = self._run_cli(pcm_f32, timeout_s=self.cfg.file_request_timeout_s)
        audio_s = pcm_f32.size / float(self.cfg.sample_rate)
        if record and self.metrics is not None:
            try:
                self.metrics.observe("file_processing_s", ms / 1000.0)
            except KeyError:
                pass
        return text, {"ms": round(ms, 1), "audio_s": round(audio_s, 3), "backend": "granite-cpp"}

    def new_stream(self, utterance_id: str) -> GraniteStreamState:
        return GraniteStreamState(utterance_id=utterance_id)

    def step(self, st: GraniteStreamState, pcm_f32: np.ndarray) -> dict:
        if st.cancelled:
            return {"ran": False, "text": st.last_text}
        arr = _as_float32(pcm_f32).reshape(-1)
        if arr.size == 0:
            return {"ran": False, "text": st.last_text}
        now = time.monotonic()
        if st.t_first_audio is None:
            st.t_first_audio = now
        st.chunks.append(arr)
        st.samples_total += arr.size
        st.samples_since_partial += arr.size

        # Emit periodic live partials once enough new audio accumulates
        if st.samples_since_partial < self._partial_samples:
            return {"ran": False, "text": st.last_text}

        st.samples_since_partial = 0
        combined = np.concatenate(st.chunks) if len(st.chunks) > 1 else st.chunks[0]
        with self._lock:
            text, ms = self._run_cli(combined, timeout_s=15.0)
        st.samples_added = st.samples_total
        st.last_text = text
        st.steps += 1
        st.t_last_step = time.monotonic()
        return {"ran": True, "text": text, "ms": round(ms, 1)}

    def finalize(self, st: GraniteStreamState) -> dict:
        if st.cancelled or not st.chunks:
            return {"text": "", "ms": 0.0}
        combined = np.concatenate(st.chunks) if len(st.chunks) > 1 else st.chunks[0]
        with self._lock:
            text, ms = self._run_cli(combined, timeout_s=30.0)
        st.samples_added = st.samples_total
        st.last_text = text
        st.chunks.clear()
        return {"text": text, "ms": round(ms, 1)}

    def cancel(self, st: GraniteStreamState) -> None:
        st.cancelled = True
        st.chunks.clear()

    def utterance_timing(self, st: GraniteStreamState) -> dict:
        return {
            "steps": st.steps,
            "backend": "granite-cpp",
            "device": self.device,
        }
