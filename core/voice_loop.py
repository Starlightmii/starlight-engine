"""The voice loop — wake → verify → ASR → LLM → TTS → speak."""
import asyncio
import logging
import time
from dataclasses import dataclass
from enum import Enum, auto

log = logging.getLogger("starlight.voice_loop")


class LoopState(Enum):
    IDLE = auto()               # Listening for wake word
    WAKE_DETECTED = auto()      # Wake word fired, verifying speaker
    LISTENING = auto()          # Capturing command audio
    THINKING = auto()           # ASR done, LLM generating
    SPEAKING = auto()           # TTS playing
    BARGE_IN = auto()           # User interrupted


@dataclass
class VoiceLoopMetrics:
    turns: int = 0
    wake_detections: int = 0
    verified: int = 0
    rejected: int = 0
    errors: int = 0
    last_turn_ms: float = 0.0


class VoiceLoop:
    def __init__(self, bus, config, tts):
        self.bus = bus
        self.config = config
        self.tts = tts
        self.state = LoopState.IDLE
        self.metrics = VoiceLoopMetrics()
        self._running = False

    async def run(self):
        self._running = True
        log.info("Voice loop running")
        while self._running:
            try:
                await self._tick()
            except asyncio.CancelledError:
                break
            except Exception as e:
                log.error(f"Voice loop error: {e}", exc_info=True)
                self.metrics.errors += 1
                await asyncio.sleep(1)

    async def _tick(self):
        """One iteration of the voice loop."""
        if self.state == LoopState.IDLE:
            await self._listen_for_wake()
        elif self.state == LoopState.WAKE_DETECTED:
            await self._verify_and_listen()
        elif self.state == LoopState.LISTENING:
            await self._capture_command()
        elif self.state == LoopState.THINKING:
            await self._generate_response()
        elif self.state == LoopState.SPEAKING:
            await self._speak_response()
        else:
            await asyncio.sleep(0.1)

    async def _listen_for_wake(self):
        """Listen for wake word. Placeholder — actual detection via wake_verify."""
        # In a full integration, the mic capture callback fires
        # wake_verify.detect(), which sets the state.
        # For now, just sleep and check.
        await asyncio.sleep(0.1)
        # Simulated: transition to WAKE_DETECTED after 5s for testing
        # self.state = LoopState.WAKE_DETECTED

    async def _verify_and_listen(self):
        """Verify speaker, then start capturing command."""
        # Speaker verification via ECAPA-TDNN
        # On success → LISTENING
        # On failure → back to IDLE
        self.metrics.wake_detections += 1
        self.state = LoopState.LISTENING

    async def _capture_command(self):
        """Capture command audio until silence."""
        # ASR streaming happens here (Nemotron WebSocket)
        # On silence → THINKING
        self.state = LoopState.THINKING

    async def _generate_response(self):
        """Send transcript to LLM, get response."""
        # OmniRouter cloud LLM call
        # On response → SPEAKING
        self.state = LoopState.SPEAKING

    async def _speak_response(self):
        """Speak the response via TTS."""
        await self.tts.synthesize_sync("Hello, this is Starlight speaking.")
        # Handle barge-in
        # On complete → IDLE
        self.metrics.turns += 1
        self.state = LoopState.IDLE

    def stop(self):
        self._running = False