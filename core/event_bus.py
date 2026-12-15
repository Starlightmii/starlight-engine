#!/usr/bin/env python3
"""The Heartbeat of Starlight Engine — The Event Bus.

An asyncio-based central dispatcher that connects all components:
- ASR partials → Context Builder → LLM → TTS
- TTS "speaking" events → VAD mute → ASR re-enable
- Backchannel triggers → Audio output
- Toggle changes → Instant provider swaps

All events are typed dataclasses for type safety and introspection.
"""

import asyncio
import uuid
import time
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

# Event type tags (string IDs for serialization / Redis / Kafka)
TAG_ASR_PARTIAL = "asr_partial"
TAG_ASR_FINAL = "asr_final"
TAG_LLM_RESPONSE = "llm_response"
TAG_TTS_START = "tts_start"
TAG_TTS_DONE = "tts_done"
TAG_VAD_TRIGGER = "vad_trigger"
TAG_TOGGLE_CHANGE = "toggle_change"
TAG_SYSTEM_STATUS = "system_status"

MAX_QUEUE_SIZE = 1000
HEARTBEAT_INTERVAL = 5.0  # seconds


@dataclass
class Event:
    """Base event object."""

    id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    timestamp: float = field(default_factory=time.time)
    src: str = ""  # component that emitted the event
    tags: Set[str] = field(default_factory=set)


@dataclass
class ASRPartial(Event):
    """ASR heard something — may be interim."""
    text: str = ""
    confidence: float = 0.0


@dataclass
class ASRFinal(Event):
    """ASR finished a segment."""
    text: str = ""
    duration: float = 0.0


@dataclass
class LLmResponse(Event):
    """LLM finished thinking."""
    role: str = "assistant"
    content: str = ""
    citations: List[str] = field(default_factory=list)


@dataclass
class TTSSpeak(Event):
    """TTS started speaking specific text."""
    text: str = ""
    voice: str = "qiqi"
    request_id: str = ""


@dataclass
class TTSDone(Event):
    """TTS finished playback."""
    request_id: str = ""
    audio_file: str = ""


@dataclass
class VADTrigger(Event):
    """Semantic VAD decided a full sentence is ready."""
    text: str = ""
    urgency: float = 0.5  # 0.0 = calm, 1.0 = urgent


@dataclass
class ToggleChange(Event):
    """A config toggle was flipped."""
    key: str = ""
    value: Any = None
    source: str = "cli"  # cli, api, tui


@dataclass
class SystemStatus(Event):
    """Runtime status or diagnostic alert."""
    msg: str = ""
    details: Dict[str,Any] = field(default_factory=dict)


class EventBus:
    """Asyncio EventBus — the central message router."""

    def __init__(self, loop: Optional[asyncio.AbstractEventLoop] = None):
        self.loop = loop  # May be None — set later via set_loop()
        # topic -> list of (callback, async)
        self._subscribers: Dict[str, List[Callable]] = {}
        self._lock = threading.RLock()
        self._metrics = {
            "events_published": 0,
            "events_delivered": 0,
            "events_dropped": 0,
        }

    # ---- Subscription ----

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Set the running event loop (called from main.py)."""
        self.loop = loop

    def subscribe(self, topic: str, callback: Callable[[Event],None]) -> None:
        """Register even before the engine's event loop starts."""
        with self._lock:
            self._subscribers.setdefault(topic,[]).append(callback)

    def _subscribe_sync(self,topic,callback):
        self.subscribe(topic,callback)

    async def publish(self,event: Event) -> None:
        topic=self._event_topic(event)
        with self._lock:
            handlers=list(self._subscribers.get(topic,[]))
            self._metrics["events_published"]+=1
        # Never hold the registry lock across a callback or await. A handler
        # is allowed to publish a follow-up event.
        for cb in handlers:
            try:
                outcome=cb(event)
                if asyncio.iscoroutine(outcome):
                    await outcome
                with self._lock:
                    self._metrics["events_delivered"]+=1
            except Exception as e:
                print(f"[EventBus] handler error on {topic}: {type(e).__name__}")
                with self._lock:
                    self._metrics["events_dropped"]+=1

    def schedule(self,coro):
        """Schedule from the engine loop, a worker thread, or a CLI."""
        try:
            running=asyncio.get_running_loop()
        except RuntimeError:
            running=None
        if self.loop is not None and self.loop.is_running() and self.loop is not running:
            return asyncio.run_coroutine_threadsafe(coro,self.loop)
        if running is not None:
            return running.create_task(coro)
        return asyncio.run(coro)

    def _event_topic(self, event: Event) -> str:
        """Derive the topic string from the event type."""
        cls_name = type(event).__name__
        # Map class name to tag
        mapping = {
            "ASRPartial": TAG_ASR_PARTIAL,
            "ASRFinal": TAG_ASR_FINAL,
            "LLmResponse": TAG_LLM_RESPONSE,
            "TTSSpeak": TAG_TTS_START,
            "TTSDone": TAG_TTS_DONE,
            "VADTrigger": TAG_VAD_TRIGGER,
            "ToggleChange": TAG_TOGGLE_CHANGE,
            "SystemStatus": TAG_SYSTEM_STATUS,
        }
        return mapping.get(cls_name, TAG_SYSTEM_STATUS)

    # ---- Utility ----

    def metrics(self) -> Dict[str, int]:
        return dict(self._metrics)

    def reset_metrics(self) -> None:
        self._metrics = {"events_published": 0, "events_delivered": 0, "events_dropped": 0}


# ---- Global bus instance ----

_bus: Optional[EventBus] = None


def get_bus() -> EventBus:
    """Singleton accessor — every module should use the same bus."""
    global _bus
    if _bus is None:
        _bus = EventBus()
    return _bus


def init_bus(loop: asyncio.AbstractEventLoop) -> EventBus:
    """Explicit initialization for testing / main.py."""
    global _bus
    _bus = EventBus()
    _bus.set_loop(loop)
    return _bus


# ---- Convenience publishers (shorthand for modules) ----

def asr_partial(text: str, confidence: float = 1.0, src: str = "asr") -> None:
    """Publish an ASR partial event."""
    bus = get_bus()
    bus.schedule(
        bus.publish(ASRPartial(text=text, confidence=confidence, src=src))
    )


def asr_final(text: str, duration: float = 0.0, src: str = "asr") -> None:
    """Publish an ASR final event."""
    bus = get_bus()
    bus.schedule(
        bus.publish(ASRFinal(text=text, duration=duration, src=src))
    )


def llm_response(content: str, role: str = "assistant", citations: List[str] = None, src: str = "llm") -> None:
    """Publish an LLM response event."""
    bus = get_bus()
    bus.schedule(
        bus.publish(LLmResponse(content=content, role=role, citations=citations or [], src=src))
    )


def tts_start(text: str, voice: str = "qiqi", request_id: str = "") -> None:
    """Publish a TTS start event."""
    bus = get_bus()
    bus.schedule(
        bus.publish(TTSSpeak(text=text, voice=voice, request_id=request_id))
    )


def tts_done(request_id: str = "", audio_file: str = "") -> None:
    """Publish a TTS done event."""
    bus = get_bus()
    bus.schedule(
        bus.publish(TTSDone(request_id=request_id, audio_file=audio_file))
    )


def vad_trigger(text: str, urgency: float = 0.5, src: str = "vad") -> None:
    """Publish a semantic VAD trigger event."""
    bus = get_bus()
    bus.schedule(
        bus.publish(VADTrigger(text=text, urgency=urgency, src=src))
    )


def toggle_change(key: str, value: Any, source: str = "cli") -> None:
    """Publish a toggle change event."""
    bus = get_bus()
    bus.schedule(
        bus.publish(ToggleChange(key=key, value=value, source=source))
    )


def system_status(msg: str, details: Dict[str, Any] = None) -> None:
    """Publish a system status event."""
    bus = get_bus()
    bus.schedule(
        bus.publish(SystemStatus(msg=msg, details=details or {}))
    )