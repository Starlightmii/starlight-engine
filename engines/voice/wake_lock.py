"""Strict silent lock and an optional 16 kHz, CPU-only keyword listener.

The pipeline owns capture and AEC. This module never opens an audio device.
Public status, model requests and log messages do not contain the lock phrase.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import logging
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
import unicodedata

import control_state
import power_modes

LOG = logging.getLogger("starlight.wake_lock")
DEFAULT_WAKE = ("starlight wake up", "moonlight wake up", "zero two wake up")
INSTALL = "Voice unlock needs sherpa-onnx and the English KWS model. Use the UI or POST /power/unlock."
_DIGITS = "zero one two three four five six seven eight nine".split()


def normalize(phrase):
    if not isinstance(phrase, str):
        return ""
    phrase = unicodedata.normalize("NFKC", phrase).casefold().replace("’", "'")
    phrase = re.sub(r"(?<=\w)'(?=\w)", "", phrase)
    phrase = re.sub("[0-9]", lambda m: " " + _DIGITS[int(m[0])] + " ", phrase)
    return " ".join(re.findall(r"[^\W_]+", phrase, flags=re.UNICODE))


def validate_phrase(phrase):
    if (not isinstance(phrase, str) or not normalize(phrase) or len(phrase) > 240
            or any(ord(ch) < 32 for ch in phrase)):
        raise ValueError("Choose a nonempty spoken phrase of at most 240 characters.")
    return phrase.strip()


def model_dir():
    return Path(os.environ.get("STARLIGHT_KWS_DIR") or control_state.directory() / "models/sherpa-kws")


def keyword_lines(phrases, processor, tokens, *, boost=1.5, threshold=0.35):
    if not (math.isfinite(boost) and 0 < boost <= 10 and 0 < threshold <= 1):
        raise ValueError("Invalid keyword tuning")
    lines = []
    for index, phrase in enumerate(phrases):
        text = normalize(validate_phrase(phrase)).upper()
        pieces = processor.encode(text, out_type=str)
        if (not pieces or not re.fullmatch("[A-Z ]+", text)
                or any(p not in tokens or p.startswith(("<", "#", ":", "@")) for p in pieces)):
            raise ValueError("Unsupported tokens for English KWS")
        # Only model vocabulary and an opaque label enter sherpa's grammar.
        lines.append(f"{' '.join(pieces)} :{boost} #{threshold} @key{index}")
    return "\n".join(lines) + "\n"


class PhraseBoundary:
    """Reject a keyword embedded in a longer utterance.

    Keep just 20 ms energy measurements. Sherpa timestamps mark token onsets,
    so allow a short lead and space for the end of the final syllable.
    """
    def __init__(self):
        self.frames = deque(maxlen=3200)
        self.samples = 0
        self.pending = None

    def accept(self, audio):
        import numpy as np
        for offset in range(0, len(audio), 320):
            frame = audio[offset:offset+320]
            level = float(np.sqrt(np.dot(frame, frame) / len(frame)))
            self.samples += len(frame)
            self.frames.append((self.samples / 16000, level))

    def candidate(self, phrase, times):
        if not times or not all(math.isfinite(t) and t >= 0 for t in times):
            return
        start, end = times[0], times[-1]
        if start > end or not 0 <= self.samples / 16000 - end <= 2.:
            return
        # An adaptive floor tolerates steady room noise. Keep a fixed lower
        # bound so digital silence and tiny residual AEC samples cannot veto.
        band = sorted(rms for t, rms in self.frames if start - 2.5 < t < start - .28)
        threshold = max(.003, min(.024, band[len(band)//6] * 3.5)) if band else .003
        before = sum(rms > threshold for t, rms in self.frames if start - .88 < t < start - .35)
        if before < 4:
            self.pending = (phrase, end, threshold)

    def finish(self):
        if not self.pending:
            return None
        phrase, end, threshold = self.pending
        if self.samples / 16000 < end + .82:
            return None
        self.pending = None
        after = sum(rms > threshold for t, rms in self.frames if end + .48 < t <= end + .82)
        return phrase if after < 4 else None


class CpuSpotter:
    def __init__(self, phrases, *, directory=None, boost=None, threshold=None, standalone=True):
        import sentencepiece
        import sherpa_onnx
        directory = Path(directory or model_dir())
        self.phrases = tuple(phrases)
        self.boundary = PhraseBoundary() if standalone else None
        self._silence = 0
        self._idle = standalone
        self._preroll = deque(maxlen=7)
        self._levels = deque(maxlen=40)
        self._onset = []
        self._onset_samples = 0
        self._gain = 1.0
        if not self.phrases:
            raise ValueError("Keyword list is empty")
        paths = {key: directory / f"{key}-epoch-12-avg-2-chunk-16-left-64.onnx"
                 for key in ("encoder", "decoder", "joiner")}
        paths["tokens"] = directory / "tokens.txt"
        if not all(path.is_file() and path.stat().st_size for path in paths.values()):
            raise FileNotFoundError("Incomplete English KWS model")
        processor = sentencepiece.SentencePieceProcessor(model_file=str(directory / "bpe.model"))
        tokens = {line.split()[0] for line in paths["tokens"].read_text(encoding="utf-8").splitlines()
                  if line.strip()}
        keywords = keyword_lines(
            self.phrases, processor, tokens,
            boost=float(os.getenv("STARLIGHT_KWS_BOOST", "1.5")) if boost is None else boost,
            threshold=float(os.getenv("STARLIGHT_KWS_THRESHOLD", "0.35")) if threshold is None else threshold)
        # The C++ constructor reads the file synchronously. No dictionary of
        # a user's private phrases is left on disk after instantiation.
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".keywords.txt") as f:
            f.write(keywords)
            f.flush()
            self.kws = sherpa_onnx.KeywordSpotter(
                **{k: str(v) for k, v in paths.items()}, keywords_file=f.name,
                provider="cpu", num_threads=2, sample_rate=16000, max_active_paths=32,
                num_trailing_blanks=3, keywords_score=1.5, keywords_threshold=0.35)
            self.stream = self.kws.create_stream()

    def feed(self, samples):
        import numpy as np
        x = np.asarray(samples)
        if not x.size:
            return None
        audio = x.astype(np.float32, copy=False).reshape(-1)
        if x.dtype.kind in "iu":
            audio = audio / 32768.0
        if not self.boundary:
            return self._consume(audio)
        # Start a fresh decoding stream at an utterance boundary. Native
        # keyword timestamps are relative to a stream and can restart after
        # silence. Carrying an old clock would discard later valid phrases.
        for offset in range(0, len(audio), 1280):
            chunk = audio[offset:offset+1280]
            # Estimate the room level before amplification. A fan must not keep
            # the stream clock running through long gaps between utterances.
            level = math.sqrt(float(np.dot(chunk, chunk)) / len(chunk))
            self._levels.append(level)
            floor = (min(.006, sorted(self._levels)[len(self._levels) // 8])
                     if len(self._levels) >= 10 else 0.)
            if self._idle:
                if not self._onset and level < max(.00055, floor * 2.6):
                    self._preroll.append(chunk.copy())
                    continue
                # Estimate one gain from the first 320 ms. Changing gain every
                # frame distorts phonemes. Only the CPU keyword branch receives
                # this copy, never the mic, VAD, echo canceller or ASR.
                self._onset.append(chunk.copy())
                self._onset_samples += len(chunk)
                if self._onset_samples < 5120:
                    continue
                peak = max(float(np.max(np.abs(frame))) for frame in self._onset)
                self._gain = min(7., .21 / max(peak, .001)) if peak < .065 else 1.
                self._idle = False
                self.stream = self.kws.create_stream()
                self._streams = [(self.stream, 0.)]
                # Shift by 55, 95 and 240 ms to cover different chunk
                # alignments with one shared model, never extra microphones.
                for padding in (880, 1520, 3840):
                    shifted = self.kws.create_stream()
                    shifted.accept_waveform(16000, np.zeros(padding, dtype=np.float32))
                    self._streams.append((shifted, padding / 16000))
                self.boundary = PhraseBoundary()
                chunk = np.concatenate([*self._preroll, *self._onset])
                self._preroll.clear()
                self._onset.clear()
                self._onset_samples = 0
            if self._gain != 1.:
                chunk = np.clip(chunk * self._gain, -1., 1.)
            quiet = level < max(.0015 / self._gain, 2. * floor)
            self._silence = self._silence + len(chunk) if quiet else 0
            result = self._consume(chunk)
            if result or self._silence >= 16000:
                self._idle = True
                self._silence = 0
            if result:
                return result
        return None

    def _consume(self, audio):
        # The transducer can miss a word depending on its position within a
        # decoder chunk. Evaluate short offsets in one CPU batch, sharing the
        # same model, samples and end-of-utterance check across hypotheses.
        if self.boundary:
            self.boundary.accept(audio)
        streams = self._streams if self.boundary else [(self.stream, 0)]
        for stream, _ in streams:
            stream.accept_waveform(16000, audio)
        while True:
            ready = [(s, delay) for s, delay in streams if self.kws.is_ready(s)]
            if not ready:
                break
            if len(ready) == 1:
                self.kws.decode_stream(ready[0][0])
            else:
                self.kws.decode_streams([s for s, _ in ready])
            for stream, delay in ready:
                if self.boundary:
                    # get_result consumes the result, including timestamps.
                    result = self.kws.keyword_spotter.get_result(stream)
                    match = result.keyword.strip()
                else:
                    match = self.kws.get_result(stream)
                if match:
                    for index, phrase in enumerate(self.phrases):
                        if match == f"key{index}":
                            if self.boundary:
                                self.boundary.candidate(phrase, [t - delay for t in result.timestamps])
                            else:
                                self.kws.reset_stream(stream)
                                return phrase
        return self.boundary.finish() if self.boundary else None


def _blank():
    return {"locked": False, "unlock_phrase": "", "locked_at": "", "previous_mode": "boost"}


class WakeLock:
    def __init__(self, path=None, *, power=None, factory=CpuSpotter, clock=time.monotonic,
                 on_silence=None, on_ready=None, on_configure=None, asr_ready=None):
        self.path = Path(path) if path else control_state.directory() / "wake_lock.json"
        self.power = power or power_modes.manager()
        self.factory, self.clock = factory, clock
        self.on_silence, self.on_ready, self.on_configure = on_silence, on_ready, on_configure
        self._mutex = threading.RLock()
        self._listener = None
        self._next_fire = -math.inf
        self._triggering = False
        self._recovering = False
        self._gate = False
        self.generation = 0
        self.error = ""
        self._fallback = False
        self.asr_ready = asr_ready
        self._state = _blank()
        try:
            state = control_state.load(self.path)
            if state:
                if type(state.get("locked")) is not bool or not isinstance(state.get("locked_at"), str):
                    raise ValueError("Invalid wake-lock state")
                if state["locked"]:
                    validate_phrase(state.get("unlock_phrase"))
                    previous = state.get("previous_mode")
                    flags = state.get("previous_components")
                    if (previous not in (*power_modes.MODES, "custom")
                            or (previous == "custom" and flags is None)
                            or (flags is not None and (
                                not isinstance(flags, dict) or flags.keys() != power_modes.UNITS.keys()
                                or any(type(value) is not bool for value in flags.values())
                                or power_modes.mode_for(flags) != previous))):
                        raise ValueError("Invalid previous power mode")
                    self._state = state
        except (ValueError, OSError):
            self._state["locked"] = True
            self.error = "Unreadable lock state. Use the UI or POST /power/unlock."

    @property
    def locked(self):
        return self._gate or self._state["locked"]

    @property
    def bypass_asr(self):
        return (self._recovering or self._triggering or self._gate
                or self.power.transitioning or not self.power.desired["stt"]
                or (self.locked and not self._fallback))

    def status(self):
        listener = ("cpu_kws" if self._listener is not None else
                    "asr_fallback" if self.locked and not self.bypass_asr else
                    "unavailable" if self.bypass_asr else "normal")
        return {"locked": self.locked, "locked_at": self._state["locked_at"],
                "previous_mode": self._state["previous_mode"] if self.locked else None,
                "listener": listener, "notice": self.error,
                "recovering": self._recovering or self._triggering}

    def _choose_fallback(self, flags):
        # A requested component is not evidence of a running recognizer.
        # The live binding supplies a bounded, loopback-only readiness probe.
        available = bool(flags["stt"] and self.locked and self._state["unlock_phrase"])
        if available and self.asr_ready:
            try:
                available = bool(self.asr_ready())
            except Exception:
                available = False
        self._fallback = available
        self.error = ("CPU keyword listener unavailable. Using local ASR for exact unlock."
                      if available else INSTALL)

    def configure(self, flags=None):
        """Invoked at startup or a mode boundary. Keep model loading off capture."""
        flags = flags or self.power.desired
        with self._mutex:
            self._fallback = False
            phrase = self._state["unlock_phrase"]
            if self._state["locked"] and not phrase:
                return self.status()
            phrases = (phrase,) if self._state["locked"] else DEFAULT_WAKE if not flags["stt"] else ()
            self._listener = None
            self.error = ""
            if phrases:
                try:
                    self._listener = self.factory(phrases)
                except Exception as exc:
                    LOG.warning("CPU keyword listener unavailable (%s)", type(exc).__name__)
                    self._choose_fallback(flags)
            if self.on_configure:
                self.on_configure(flags)
            return self.status()

    def lock(self, phrase):
        phrase = validate_phrase(phrase)
        with self._mutex:
            if self.locked:
                return {"ok": False, "message": "Already locked. Unlock first.", **self.status()}
            self._gate = True
            self.generation += 1
            try:
                data = dict(locked=True, unlock_phrase=phrase,
                            locked_at=datetime.now(timezone.utc).isoformat(),
                            previous_mode=self.power.mode, previous_components=self.power.desired.copy())
                control_state.save(self.path, data)
                self._state = data
                if self.on_silence:
                    self.on_silence()
                self.configure()
            finally:
                self._gate = False
            return {"ok": True, "message": self.error or "Locked. Speech and actions paused.", **self.status()}

    def unlock(self, *, restore=True, confirm=True, _generation=None):
        if type(restore) is not bool or type(confirm) is not bool:
            raise ValueError("restore and confirm must be boolean")
        with self._mutex:
            if not self.locked or (_generation is not None and _generation != self.generation):
                return {"ok": True, "changed": False, "message": "Already unlocked.", **self.status()}
            data = self._state
            blank = _blank()
            control_state.save(self.path, blank)
            self._state = blank
            self._listener = None
            self.generation += 1
            generation = self.generation
            self._next_fire = self.clock() + 3.0
            self._recovering = True
        result = None
        try:
            if restore:
                previous = data.get("previous_components")
                if previous and previous != self.power.desired:
                    result = self.power.restore(previous)
                elif not previous and data.get("previous_mode") in power_modes.MODES and data["previous_mode"] != self.power.mode:
                    result = self.power.set_mode(data["previous_mode"])
            self.configure()
        finally:
            self._recovering = False
        ok = result is None or result["ok"]
        message = "Online. Ready when you are." if ok else "Unlocked. Some engines are still unavailable."
        if self.on_ready and confirm and not self.locked and self.generation == generation:
            self.on_ready(message, True)
        return {"ok": ok, "changed": True, "message": message, **self.status(), "power": result}

    def transcript(self, text):
        """Only a complete normalized match from local fallback ASR may unlock."""
        with self._mutex:
            if (not self.locked or self.bypass_asr or self.clock() < self._next_fire
                    or normalize(text) != normalize(self._state["unlock_phrase"])):
                return None
            generation = self.generation
        return self.unlock(_generation=generation)

    def feed(self, chunk):
        """Consume one AEC-cleaned chunk. True means never forward it to VAD/ASR."""
        if not self.bypass_asr:
            return False
        listener = self._listener
        if (not listener or self._gate or self._triggering or self._recovering
                or self.power.transitioning or self.clock() < self._next_fire):
            return True
        try:
            phrase = listener.feed(chunk)
        except Exception as exc:
            LOG.warning("Keyword stream failed (%s)", type(exc).__name__)
            with self._mutex:
                if self._listener is listener:
                    self._listener = None
                    self.error = INSTALL
                    if self.locked and self.power.desired["stt"]:
                        threading.Thread(target=self._stream_fallback, args=(self.generation,),
                                         name="keyword-fallback", daemon=True).start()
            return True
        if not phrase:
            return True
        with self._mutex:
            if (listener is not self._listener or self._triggering or self.clock() < self._next_fire
                    or (self.locked and normalize(phrase) != normalize(self._state["unlock_phrase"]))
                    or (not self.locked and phrase not in DEFAULT_WAKE)):
                return True
            self._next_fire = self.clock() + 3.0
            self._triggering = True
            args = (self.generation, self.locked)
        # Never block capture on disk, systemctl, model readiness or playback.
        threading.Thread(target=self._trigger, args=args, name="starlight-keyword", daemon=True).start()
        return True

    def _stream_fallback(self, generation):
        with self._mutex:
            if generation == self.generation and self.locked and not self._listener:
                self._choose_fallback(self.power.desired)

    def _trigger(self, generation, unlocking):
        try:
            if generation != self.generation:
                return
            if unlocking:
                self.unlock(_generation=generation)
            elif not self.locked:
                result = self.power.set_mode("boost")
                if self.on_ready and not self.locked and generation == self.generation:
                    self.on_ready("Online. Ready when you are." if result["ok"] else
                                  "Some engines are still unavailable.", True)
        except Exception as exc:
            LOG.warning("Wake action failed (%s)", type(exc).__name__)
        finally:
            self._triggering = False


_DEFAULT = None
_MUTEX = threading.Lock()


def controller():
    global _DEFAULT
    path = control_state.directory() / "wake_lock.json"
    if _DEFAULT is None or _DEFAULT.path != path:
        with _MUTEX:
            if _DEFAULT is None or _DEFAULT.path != path:
                _DEFAULT = WakeLock(path)
    return _DEFAULT


def locked():
    return controller().locked


def speech_blocked():
    return locked() or not power_modes.enabled("tts")
