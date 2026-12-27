"""Backchannel player — ChatGPT Advanced Voice style engagement.

While the user is speaking, she stays quiet and drops short engagement
acks ("mm-hmm", "yeah", "uh-huh") into the user's pauses — never talking
over them, replying only after the full utterance is done.

Design (mirrors ChatGPT Live / LiveKit turn-taking guidance):
  - Trigger only after the user has spoken >= min_utterance seconds.
  - Trigger on a short pause (trigger_silence) — a natural "keep going" cue.
  - Cooldown between acks + max per utterance so she doesn't overdo it.
  - While an ack plays, mic chunks are NOT added to the command buffer
    (the ack's speaker echo would otherwise be transcribed by ASR).
  - Pre-synthesized WAVs per voice (zero latency, no GPU contention).
"""

import glob
import os
import random
import time
import wake_lock
import logging

logger = logging.getLogger("moonlight.backchannel")

BACKCHANNEL_DIR = os.path.expanduser("~/.hermes/moonlight-tts/backchannels_en")


class BackchannelPlayer:
    """Plays short engagement acks into the user's pauses while recording."""

    def __init__(
        self,
        enabled: bool = True,
        trigger_silence: float = 0.5,
        cooldown: float = 4.0,
        max_per_utterance: int = 3,
        min_utterance: float = 2.0,
    ):
        self.enabled = enabled
        self.trigger_silence = trigger_silence
        self.cooldown = cooldown
        self.max_per_utterance = max_per_utterance
        self.min_utterance = min_utterance

        # Per-utterance state
        self._count = 0
        self._last_play = 0.0
        self._speech_elapsed = 0.0

        # Mute window: while an ack plays, mic chunks must not enter the
        # command buffer (speaker echo would pollute ASR).
        self._mute_until = 0.0

        # Cache of loaded acks: voice -> list[(path, duration_s)]
        self._cache: dict[str, list[tuple[str, float]]] = {}

    # ── state ──────────────────────────────────────────────
    def reset(self):
        """Call at the start of each new utterance (wake / conversation start)."""
        self._count = 0
        self._speech_elapsed = 0.0
        # keep _last_play (cooldown spans across utterances)

    def add_speech_time(self, dt: float):
        """Accumulate user speech time (called on speech chunks)."""
        self._speech_elapsed += dt

    def is_muted(self) -> bool:
        """True while a backchannel ack is playing (mic→buffer must pause)."""
        return time.time() < self._mute_until

    # ── playback ───────────────────────────────────────────
    def _load_voice(self, voice: str) -> list[tuple[str, float]]:
        if voice in self._cache:
            return self._cache[voice]
        entries = []
        vdir = os.path.join(BACKCHANNEL_DIR, voice)
        for path in sorted(glob.glob(os.path.join(vdir, "*.wav"))):
            try:
                import soundfile as sf
                info = sf.info(path)
                entries.append((path, info.duration))
            except Exception:
                continue
        self._cache[voice] = entries
        if entries:
            logger.info(f"[BACKCHANNEL] Loaded {len(entries)} acks for voice '{voice}'")
        else:
            logger.warning(f"[BACKCHANNEL] No acks found for voice '{voice}' in {vdir}")
        return entries

    def maybe_play(self, voice: str, silence_duration: float) -> bool:
        """Play an engagement ack if the user paused long enough.

        Args:
            voice: TTS voice of the active persona ("qiqi"/"mi").
            silence_duration: current user pause length in seconds (from VAD).

        Returns:
            True if an ack started playing (caller should mute the buffer).
        """
        if not self.enabled or wake_lock.speech_blocked():
            return False
        now = time.time()
        if self.is_muted():
            return False
        if self._count >= self.max_per_utterance:
            return False
        if self._speech_elapsed < self.min_utterance:
            return False
        if silence_duration < self.trigger_silence:
            return False
        if now - self._last_play < self.cooldown:
            return False

        entries = self._load_voice(voice)
        if not entries:
            return False

        path, duration = random.choice(entries)
        try:
            import soundfile as sf
            import sounddevice as sd
            audio, sr = sf.read(path)
            if wake_lock.speech_blocked():
                return False
            sd.play(audio, sr, blocking=False)
        except Exception as e:
            logger.warning(f"[BACKCHANNEL] play failed: {e}")
            return False

        self._count += 1
        self._last_play = now
        # Mute mic→buffer for the ack's duration + 450ms of speaker/room
        # ring-out. 150ms was measurably too short: the tail landed in the
        # command buffer and ASR transcribed the ack itself ('yeah',
        # 'mm-hmm') as part of the user's command.
        self._mute_until = now + duration + 0.45
        logger.info(
            f"[BACKCHANNEL] ack #{self._count} '{os.path.basename(path)}' "
            f"(pause={silence_duration:.2f}s, spoken={self._speech_elapsed:.1f}s)"
        )
        return True

    def play_presence_ack(self, voice: str) -> bool:
        """Play an instant presence ack right after the wake word (2026-08-16).

        The user's request: after saying the wake word, she should FEEL present
        immediately — a short "mm-hmm"/"yeah" from pre-synthesized WAVs (zero
        latency, no GPU/TTS round-trip). This is the "I'm here, listening" cue.
        Mutes the mic→buffer for the ack's duration so her own ack isn't
        transcribed as part of the command.
        """
        if not self.enabled or wake_lock.speech_blocked():
            return False
        if self.is_muted():
            return False
        entries = self._load_voice(voice)
        if not entries:
            return False
        path, duration = random.choice(entries)
        try:
            import soundfile as sf
            import sounddevice as sd
            audio, sr = sf.read(path)
            if wake_lock.speech_blocked():
                return False
            sd.play(audio, sr, blocking=False)
        except Exception as e:
            logger.warning(f"[BACKCHANNEL] presence ack failed: {e}")
            return False
        now = time.time()
        self._last_play = now
        self._mute_until = now + duration + 0.45
        logger.info(f"[BACKCHANNEL] presence ack '{os.path.basename(path)}' (wake)")
        return True

    def silence(self):
        if self.is_muted():
            import sounddevice as sd
            sd.stop()
        self.reset()

    def stats(self) -> dict:
        return {
            "enabled": self.enabled,
            "count_this_utterance": self._count,
            "speech_elapsed": round(self._speech_elapsed, 2),
            "muted": self.is_muted(),
        }
