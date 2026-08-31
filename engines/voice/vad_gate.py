"""Wake-path VAD gate — Silero VAD v6 ONNX, hysteresis, sub-ms per 32ms frame.

One ORT session per process, shared by wake-word + clap gating. VADEngine
(vad_engine.py) is kept for the POST-WAKE command VAD (main.py:1564); this
gate answers one question per chunk: "is there speech RIGHT NOW?"

Model: vendored silero-vad 6.2.1 ONNX (vendor/silero_v6.onnx, MIT).
I/O: input(1,512) f32 @16kHz, state(2,1,128) f32, sr int64 -> prob, stateN.
Boot-network-independent: file on disk, onnxruntime CPU only, no torch.
"""
import hashlib
import logging
import os
import time

import numpy as np
import onnxruntime as ort

logger = logging.getLogger("moonlight.vad_gate")

FRAME = 512  # samples per inference (32ms @ 16kHz)

_DEFAULT_MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor", "silero_v6.onnx")


class VADGate:
    def __init__(
        self,
        model_path: str = _DEFAULT_MODEL,
        speech_on: float = 0.52,   # silence -> speech (ambient p99 0.417 + 0.10, 2026-09-01)
        speech_off: float = 0.20,  # speech -> silence (ambient p95 0.181; 2026-09-01)
                                   # measured on moonlight/zero-two m4a gap frames (n=4059)
        warmup_frames: int = 12,    # ~0.4s of state settling, no state changes
    ):
        if not os.path.isfile(model_path):
            raise FileNotFoundError(f"VADGate model not found: {model_path}")
        so = ort.SessionOptions()
        so.intra_op_num_threads = 1
        so.inter_op_num_threads = 1
        self.sess = ort.InferenceSession(
            model_path, sess_options=so, providers=["CPUExecutionProvider"]
        )
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.sr = np.array(16000, dtype=np.int64)
        # 64-sample rolling context REQUIRED by the v5/v6 ONNX contract:
        # each call feeds cat(context[-64:], frame[512]) = 576 samples
        # (mirrors silero_vad.utils_vad.OnnxWrapper.__call__)
        self._context = np.zeros(64, dtype=np.float32)
        self.speech_on = speech_on
        self.speech_off = speech_off
        self.warmup_frames = warmup_frames
        self.in_speech = False
        self.last_prob = 0.0
        self._buf = np.array([], dtype=np.float32)
        self._frames = 0
        # metrics for /debug/wake
        self.chunks_seen = 0
        self.speech_frames = 0
        self.mean_frame_ms = 0.0
        self._sha = hashlib.sha256(open(model_path, "rb").read()).hexdigest()[:12]
        logger.info(
            "[VADGate] silero_v6 %s sha=%s on=%.2f off=%.2f",
            model_path, self._sha, speech_on, speech_off,
        )

    def process_chunk(self, chunk: np.ndarray) -> dict:
        """chunk: float32 [-1,1] mono @16kHz, any length. Buffers to 512-sample
        frames; evaluates every complete frame; returns last frame's verdict."""
        self.chunks_seen += 1
        self._buf = np.concatenate([self._buf, chunk.astype(np.float32, copy=False)])
        result = None
        while len(self._buf) >= FRAME:
            frame, self._buf = self._buf[:FRAME], self._buf[FRAME:]
            t0 = time.perf_counter()
            x_in = np.concatenate([self._context, frame])[None, :]
            out = self.sess.run(
                None, {"input": x_in, "state": self.state, "sr": self.sr}
            )
            self.state = out[1]
            self._context = x_in[0, -64:]
            self._frames += 1
            self.mean_frame_ms = 0.9 * self.mean_frame_ms + 0.1 * (
                time.perf_counter() - t0
            ) * 1000
            prob = float(out[0][0][0])
            result = self._update(prob)
        if result is None:  # sub-frame chunk: reuse last verdict
            return {
                "is_speech": self.in_speech, "prob": self.last_prob,
                "changed": False, "init": self._frames <= self.warmup_frames,
            }
        return result

    def _update(self, prob: float) -> dict:
        self.last_prob = prob
        if self._frames <= self.warmup_frames:
            return {"is_speech": self.in_speech, "prob": prob, "changed": False, "init": True}
        prev = self.in_speech
        if not self.in_speech and prob > self.speech_on:
            self.in_speech = True
        elif self.in_speech and prob < self.speech_off:
            self.in_speech = False
        if self.in_speech:
            self.speech_frames += 1
        return {
            "is_speech": self.in_speech, "prob": prob,
            "changed": prev != self.in_speech, "init": False,
        }
