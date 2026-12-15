"""Module 2: Acoustic Echo Cancellation — filter TTS audio from mic input.

Uses webrtc_audio_processing if available, falls back to simple
spectral subtraction, or passthrough if neither available.
"""

import numpy as np
import logging
import threading
import time
from collections import deque

logger = logging.getLogger("moonlight.aec")


class EchoCanceller:
    """Cancel TTS playback echo from microphone input."""

    def __init__(self, sample_rate: int = 16000, enabled: bool = True):
        self.sample_rate = sample_rate
        self.enabled = enabled
        self.aec = None          # WebRTC AudioProcessing instance
        # The newest time-stamped PCM reference is consumed at most once.
        # A disconnected or delayed producer must never repeatedly subtract
        # an old speech frame from a new microphone frame.
        self.reference_buffer = deque(maxlen=4)
        # Keep a short contiguous history only while new reference frames
        # arrive. Playback/capture clocks can differ by several frames.
        self._reference_history = deque(maxlen=3)
        self._reference_lock = threading.Lock()
        self._last_reference_at = None
        self._reference_state = "waiting_reference"
        self._processed_chunks = 0
        self._suppressed_chunks = 0
        self._reference_generation = 0
        # Accepted reference frames must be accounted for, even when
        # a playback reader gets ahead of the microphone thread.
        self._reference_counts = dict(received=0, rejected=0, evicted=0,
                                      cleared=0, stale=0, mismatch=0, consumed=0)
        self._generation_discards = 0
        self._last_match = None
        self._last_alignment_ms = None
        self._init_attempted = False
        self._fallback_mode = "none"  # "webrtc" | "simple" | "none"

    def init(self):
        """Initialize AEC engine. Call once before use."""
        self._init_attempted = True

        # Try WebRTC AudioProcessing
        try:
            import webrtc_audio_processing as wap
            self.aec = wap.AudioProcessing()
            self.aec.aec_enable(True)
            self.aec.ns_enable(True)    # noise suppression
            self.aec.agc_enable(True)   # auto gain control
            self._fallback_mode = "webrtc"
            logger.info("[AEC] WebRTC AudioProcessing initialized (aec+ns+agc)")
            return
        except (ImportError, AttributeError, RuntimeError, TypeError, OSError) as exc:
            self.aec = None
            logger.info("[AEC] WebRTC backend unavailable (%s), using software fallback",
                        type(exc).__name__)

        # Fallback: simple spectral subtraction
        self._fallback_mode = "simple"
        logger.info("[AEC] Using simple echo suppression (no WebRTC)")

    def set_reference(self, tts_chunk: np.ndarray):
        """Feed TTS playback audio as echo reference signal.

        Call this when TTS plays audio through speakers.
        """
        value = np.asarray(tts_chunk)
        valid = (value.ndim == 1 and 0 < value.size <= 4096
                 and (value.dtype == np.int16 or np.issubdtype(value.dtype, np.floating))
                 and np.isfinite(value).all())
        with self._reference_lock:
            if not self.enabled or not valid:
                self._reference_counts["rejected"] += 1
                return
            now = time.monotonic()
            self._reference_counts["received"] += 1
            if len(self.reference_buffer) == self.reference_buffer.maxlen:
                self._reference_counts["evicted"] += 1
            self.reference_buffer.append((now, value.copy()))
            self._last_reference_at = now
            self._reference_state = "reference_ready"

    def clear_reference(self):
        with self._reference_lock:
            self._reference_generation += 1
            self._reference_counts["cleared"] += len(self.reference_buffer)
            self.reference_buffer.clear()
            self._reference_history.clear()
            self._last_match = None
            self._last_alignment_ms = None
            self._reference_state = "waiting_reference"

    def _take_reference(self, mic_chunk):
        with self._reference_lock:
            if not self.reference_buffer:
                return None
            fresh = tuple(self.reference_buffer)
            stamp, ref = fresh[-1]
            self.reference_buffer.clear()
            now = time.monotonic()
            max_age = max(.25, min(.5, 2 * len(ref) / self.sample_rate))
            if now - stamp > max_age:
                self._reference_history.clear()
                self._reference_counts["stale"] += len(fresh)
                self._reference_state = "stale_reference"
                return None
            if ref.shape != mic_chunk.shape or mic_chunk.ndim != 1:
                self._reference_history.clear()
                self._reference_counts["mismatch"] += len(fresh)
                self._reference_state = "frame_mismatch"
                return None
            if self._fallback_mode!="simple":
                self._reference_history.clear()
                self._reference_counts["consumed"] += 1
                self._reference_counts["evicted"] += len(fresh)-1
                return self._reference_generation,ref
            # Do not join noncontiguous frames, or cross an utterance gap.
            # A new frame is required for every attempt even when history
            # is still recent. History is cleared on detach.
            gap = max(.1, 1.8*len(ref)/self.sample_rate)
            for ts,chunk in fresh:
                if chunk.shape!=mic_chunk.shape or now-ts>max_age:
                    self._reference_history.clear()
                    self._reference_counts["mismatch" if chunk.shape!=mic_chunk.shape else "stale"] += 1
                    continue
                self._reference_counts["consumed"] += 1
                if self._reference_history:
                    prev_ts,prev=self._reference_history[-1]
                    if ts-prev_ts>gap or prev.shape!=chunk.shape:
                        self._reference_history.clear()
                self._reference_history.append((ts,chunk))
            while self._reference_history and now-self._reference_history[0][0]>max_age:
                self._reference_history.popleft()
            return self._reference_generation,tuple(chunk for _,chunk in self._reference_history) or (ref,)

    @staticmethod
    def _float_audio(chunk):
        if chunk.dtype == np.int16:
            return chunk.astype(np.float32) / 32768.0
        return chunk.astype(np.float32)

    @staticmethod
    def _restore_audio(clean, original):
        if clean.shape != original.shape or not np.isfinite(clean).all():
            raise ValueError("Invalid AEC output frame")
        clean = np.clip(clean, -1.0, 1.0)
        if original.dtype == np.int16:
            return np.clip(np.rint(clean * 32768.0), -32768, 32767).astype(np.int16)
        return clean.astype(original.dtype, copy=False)

    def process(self, mic_chunk: np.ndarray) -> np.ndarray:
        """Cancel echo from mic input using reference signal.

        Args:
            mic_chunk: int16 or float32 audio from mic

        Returns:
            clean_chunk: same dtype, echo-subtracted
        """
        if (not self.enabled or mic_chunk.ndim != 1 or not mic_chunk.size
                or not (mic_chunk.dtype == np.int16 or np.issubdtype(mic_chunk.dtype, np.floating))):
            return mic_chunk
        taken = self._take_reference(mic_chunk)
        if taken is None:
            return mic_chunk
        generation, ref = taken
        try:
            correlation,offset = None,None
            if self._fallback_mode == "webrtc" and self.aec:
                clean = self._process_webrtc(mic_chunk, ref)
            elif self._fallback_mode == "simple":
                clean,correlation,offset = self._process_simple(mic_chunk, ref)
            else:
                return mic_chunk
            changed=not np.array_equal(clean,mic_chunk)
            with self._reference_lock:
                if generation != self._reference_generation or not self.enabled:
                    # A stop/detach occurred while correlation ran outside
                    # the lock. Do not apply old playback to a fresh input.
                    self._generation_discards += 1
                    return mic_chunk
                self._processed_chunks += 1
                if changed:self._suppressed_chunks += 1
                self._last_match=correlation
                self._last_alignment_ms=offset
                if not self.reference_buffer:
                    self._reference_state = "reference_processed" if changed else "reference_unmatched"
            return clean
        except (ValueError, TypeError, RuntimeError, AttributeError, OSError) as exc:
            with self._reference_lock:
                if generation == self._reference_generation and not self.reference_buffer:
                    self._reference_state = "processing_failed"
            logger.debug("[AEC] reference processing failed: %s",type(exc).__name__)
            return mic_chunk

    def _process_webrtc(self, mic_chunk, ref):
        clean = np.asarray(self.aec.process(self._float_audio(mic_chunk),
                                            self._float_audio(ref)))
        return self._restore_audio(clean,mic_chunk)

    def _process_simple(self, mic_chunk, frames):
        """Bounded delay-aligned projection, not a room acoustic model.

        Examine up to three recent reference frames using normalized
        correlation of zero-mean windows. Never suppress weakly correlated
        audio; in particular preserve unrelated speech and background noise.
        The offset is relative to the newest reference, not device latency.
        """
        if not 0<len(mic_chunk)<=4096:
            return mic_chunk,None,None
        mic=self._float_audio(mic_chunk)
        ref=np.concatenate(tuple(self._float_audio(x) for x in frames))
        n=len(mic)
        centered=mic-mic.mean()
        mic_energy=float(np.dot(centered,centered))
        if not np.isfinite(mic_energy) or mic_energy<=1e-10 or len(ref)<n:
            return mic_chunk,None,None
        # Bound compute and use 64-bit sums for low-level physical echo.
        prefix=np.r_[0.,np.cumsum(ref,dtype=np.float64)]
        squares=np.r_[0.,np.cumsum(ref.astype(np.float64)**2)]
        sums=prefix[n:]-prefix[:-n]
        energy=np.maximum(squares[n:]-squares[:-n]-sums*sums/n,0.)
        cross=np.correlate(ref,centered,mode="valid").astype(np.float64)
        scores=np.divide(cross,np.sqrt(mic_energy*energy),
                         out=np.zeros_like(cross),where=energy>1e-10)
        # Latest equivalent window wins. A tone can have multiple peaks.
        i=int(len(scores)-1-np.argmax(scores[::-1]))
        score=float(np.clip(scores[i],-1.,1.))
        offset=round((len(ref)-n-i)*1000/self.sample_rate,1)
        if not np.isfinite(score) or score<.65 or energy[i]<=1e-10:
            return mic_chunk,score,offset
        reference=ref[i:i+n]
        reference=reference-reference.mean()
        gain=min(.6,max(0.,float(cross[i]/energy[i])))
        if gain<=0:
            return mic_chunk,score,offset
        return self._restore_audio(mic-gain*reference,mic_chunk),score,offset

    def stats(self) -> dict:
        with self._reference_lock:
            age = None if self._last_reference_at is None else max(0.,time.monotonic()-self._last_reference_at)
            state = self._reference_state
            if age is not None and age > .5 and state in ("reference_ready","reference_processed","reference_unmatched"):
                state = "stale_reference"
            return {
                "enabled": self.enabled,
                "mode": self._fallback_mode if self.enabled else "none",
                "reference_buffered": len(self.reference_buffer),
                "reference_state": state if self.enabled else "disabled",
                "reference_age_ms": None if age is None else round(age*1000,1),
                "processed_chunks": self._processed_chunks,
                "suppressed_chunks": self._suppressed_chunks,
                "reference_counts": dict(self._reference_counts),
                "generation_discards": self._generation_discards,
                "last_correlation": None if self._last_match is None else round(self._last_match,3),
                "alignment_offset_ms": self._last_alignment_ms,
            }
