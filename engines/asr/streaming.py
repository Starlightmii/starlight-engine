"""Tier A streaming ASR session — sliding-window partials + full-buffer final.

Per engines/asr/RESEARCH_streaming.md (2026-09-05), chosen over true
cache-aware decode (encoder.cache_aware_stream_step) because the dominant
cost is per-call transcribe() overhead (~1.2s fixed: temp WAV + Lhotse
dataloader construction), which the ndarray input path removes, and because
the hybrid RNNT+CTC head makes a hand-rolled streaming decoder risky.

Contract with parakeet_asr_server.py:
  feed(pcm_bytes)   — binary WS frame; odd lengths trimmed to even
  partial() -> str|None — sliding-window transcript when due; None = no send
  finish() -> str      — final: reuse partial if nothing new, else FULL buffer
  reset()              — new utterance state

Pure logic (FakeTranscriber-testable); the real transcriber is injected.
"""
import numpy as np

HALF_WINDOW_REUSED = object()  # marker: finish() reused the partial


class StreamingSession:
    def __init__(self, transcriber, sample_rate=16000, window_s=10.0,
                 min_partial_s=0.5, cadence_s=1.2):
        self.tx = transcriber
        self.sr = sample_rate
        self.window_bytes = int(window_s * sample_rate) * 2  # PCM16
        self.min_bytes = int(min_partial_s * sample_rate) * 2
        self.cadence_bytes = int(cadence_s * sample_rate) * 2  # PCM16 per frame
        self.reset()

    def reset(self):
        self.buf = bytearray()
        self._last_partial_text = None
        self._last_partial_at = 0       # buf length at last partial
        self._last_partial_covered_full = False  # window ⊇ buffer then?

    # ── feeding ──────────────────────────────────────────────────────────────
    def feed(self, pcm_bytes):
        if len(pcm_bytes) % 2:
            pcm_bytes = pcm_bytes[:-1]  # same guard as transcribe_audio()
        self.buf.extend(pcm_bytes)

    # ── partials ─────────────────────────────────────────────────────────────
    def pending(self):
        """True if partial() would run the transcriber now (due-check only)."""
        if len(self.buf) < max(self.min_bytes, 1600):
            return False
        if self._last_partial_text is None:
            return True
        return len(self.buf) - self._last_partial_at >= self.cadence_bytes

    def partial(self):
        """Transcribe the tail window if due; None when nothing to send."""
        if len(self.buf) < self.min_bytes:
            return None
        if self._last_partial_text is None:
            # first partial of the utterance: fire as soon as min audio exists
            pass
        elif len(self.buf) - self._last_partial_at < self.cadence_bytes:
            return None
        window = self._window()
        text = self.tx(bytes(window))
        covered_full = len(window) == len(self.buf)
        self._last_partial_at = len(self.buf)
        self._last_partial_covered_full = covered_full
        if text and text != self._last_partial_text:
            self._last_partial_text = text
            return text
        return None  # ran, but unchanged → caller sends nothing

    def _window(self):
        if len(self.buf) <= self.window_bytes:
            return self.buf
        return self.buf[-self.window_bytes:]

    # ── final ───────────────────────────────────────────────────────────────
    def finish(self):
        """Final transcript. Reuses the last partial iff nothing new arrived
        AND that partial covered the whole buffer (no dropped head)."""
        if not self.buf:
            return ""
        if len(self.buf) < 1600:
            return ""  # < 50 ms: empty-final guard, same as legacy server path
        if (self._last_partial_text is not None
                and self._last_partial_at == len(self.buf)
                and self._last_partial_covered_full):
            return self._last_partial_text
        text = self.tx(bytes(self.buf))
        return text or ""


# ── NeMo adapter (server only; tests never import this) ─────────────────────

def _text_from_hypothesis(result):
    if result is None:
        return ""
    if isinstance(result, list):
        result = result[0] if result else None
    if result is None:
        return ""
    if isinstance(result, list):
        result = result[0] if result else None
    if result is None:
        return ""
    if hasattr(result, "text"):
        return result.text or ""
    return str(result).strip()


def make_nemo_transcriber(get_model, sample_rate=16000):
    """Transcriber for StreamingSession: PCM16 bytes → text via the shared
    NeMo model, ndarray input path (no temp WAV, no Lhotse, no pin_memory —
    see nemo/.../transcription.py L505-519, L692-700)."""
    import torch

    def tx(pcm_bytes):
        model = get_model()
        audio = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        if audio.size == 0:
            return ""
        hyp = model.transcribe([audio], batch_size=1, num_workers=0)
        return _text_from_hypothesis(hyp)

    return tx
