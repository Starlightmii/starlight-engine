"""State core — the five separated concepts + a reactive state machine.

MODE / STATE / SCENE / PERSONA / QUALITY are independent axes. The header
shows MODE and STATE distinctly; they are never conflated. The state
machine reacts to runtime events (WakeDetected, ASRStarted, ...) and
drives both the visual field and the pipeline strip.
"""
import time
from enum import Enum


class Mode(str, Enum):
    ASCII = "ASCII"
    WAVE = "WAVE"
    HOLO = "HOLO"
    CONSTRUCT = "CONSTRUCT"


class State(str, Enum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    THINKING = "THINKING"
    SPEAKING = "SPEAKING"
    BUILDING = "BUILDING"
    ERROR = "ERROR"
    PAUSED = "PAUSED"


class Scene(str, Enum):
    CORE = "CORE"
    SPACE = "SPACE"
    CONSTRUCT = "CONSTRUCT"
    DIAGNOSTIC = "DIAGNOSTIC"
    CUSTOM = "CUSTOM"


class Persona(str, Enum):
    MOONLIGHT = "MOONLIGHT"
    ZERO_TWO = "ZERO_TWO"
    NONE = "NONE"


class Quality(str, Enum):
    AUTO = "AUTO"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    ULTRA = "ULTRA"


# Ordered lists for cycling / validation.
MODES = [m.value for m in Mode]
STATES = [s.value for s in State]
SCENES = [s.value for s in Scene]
PERSONAS = [p.value for p in Persona]
QUALITIES = [q.value for q in Quality]

# Pipeline stages in execution order (drives the bottom strip).
PIPELINE = ["MIC", "WAKE", "VERIFY", "ASR", "LLM", "TTS", "SPEAK"]

# Map a runtime State to the pipeline stage that is "active".
STATE_TO_STAGE = {
    State.IDLE: None,
    State.LISTENING: "ASR",
    State.THINKING: "LLM",
    State.SPEAKING: "TTS",
    State.BUILDING: "LLM",
    State.ERROR: None,
    State.PAUSED: None,
}

# Severity levels for the event stream (semantic, ordered).
SEVERITY = ("DEBUG", "INFO", "ACTION", "SUCCESS", "WARN", "ERROR")


def _norm(value, enum, default):
    """Normalize a string (or enum member) to an enum member."""
    if value is None:
        return default
    if isinstance(value, enum):
        return value
    try:
        return enum(str(value).upper())
    except (ValueError, AttributeError):
        return default


class AppState:
    """The single source of truth for the cockpit.

    Holds the five axes plus transient runtime data (stage timing, last
    error, construct selection). Renderers and panels read from here;
    they never mutate mode/state directly except through the setters so
    transitions stay observable.
    """

    def __init__(self):
        self.mode = Mode.WAVE
        self.state = State.IDLE
        self.scene = Scene.CORE
        self.persona = Persona.MOONLIGHT
        self.quality = Quality.AUTO
        self.debug = False            # F12 toggles developer controls

        # transient runtime
        self.stage_active = None      # current pipeline stage name
        self.stage_done = set()       # stages completed this turn
        self.stage_failed = set()     # stages that errored this turn
        self.last_error = ""
        self.error_until = 0.0        # ERROR state auto-recovers after this ts
        self.prev_state = State.IDLE  # state to return to after BUILDING
        self.construct_sel = None     # selected entity id in CONSTRUCT
        self.fps = 0.0
        self.frame_ms = 0.0
        self.particle_count = 0
        self.wave_count = 0
        self.changed_cells = 0
        self.bytes_per_frame = 0

        self._listeners = []

    # ── axis setters (observable) ──────────────────────────────────────
    def set_mode(self, value):
        m = _norm(value, Mode, self.mode)
        if m != self.mode:
            old, self.mode = self.mode, m
            # CONSTRUCT mode implies the CONSTRUCT scene; leaving it returns
            # to CORE. This keeps mode and scene consistent without mixing them.
            if m == Mode.CONSTRUCT:
                self.scene = Scene.CONSTRUCT
            elif self.scene == Scene.CONSTRUCT:
                self.scene = Scene.CORE
            self._emit("mode", old, m)
        return self.mode

    def set_state(self, value):
        s = _norm(value, State, self.state)
        if s != self.state:
            old, self.state = self.state, s
            self._emit("state", old, s)
        return self.state

    def set_scene(self, value):
        sc = _norm(value, Scene, self.scene)
        if sc != self.scene:
            old, self.scene = self.scene, sc
            self._emit("scene", old, sc)
        return self.scene

    def set_persona(self, value):
        p = _norm(value, Persona, self.persona)
        if p != self.persona:
            old, self.persona = self.persona, p
            self._emit("persona", old, p)
        return self.persona

    def set_quality(self, value):
        q = _norm(value, Quality, self.quality)
        if q != self.quality:
            old, self.quality = self.quality, q
            self._emit("quality", old, q)
        return self.quality

    def toggle_debug(self):
        self.debug = not self.debug
        self._emit("debug", not self.debug, self.debug)
        return self.debug

    # ── event reactions (runtime -> state) ─────────────────────────────
    def on_event(self, name, payload=None):
        """React to a runtime event. Returns True if state changed."""
        payload = payload or {}
        name = str(name).lower()
        changed = False

        if name in ("wakedetected", "wake"):
            self._reset_turn()
            self.stage_active = "WAKE"
            self.stage_done.add("MIC")
            changed |= self.set_state(State.LISTENING) is not None
            self.stage_active = "ASR"

        elif name in ("asrstarted", "asr_started"):
            self.stage_active = "ASR"
            self.stage_done.add("WAKE")
            if self.state != State.LISTENING:
                self.set_state(State.LISTENING)

        elif name in ("asrfinal", "asr_final", "asrcomplete"):
            self.stage_done.add("ASR")

        elif name in ("llmstarted", "llm_started", "thinking"):
            self.stage_active = "LLM"
            self.stage_done.add("ASR")
            self.set_state(State.THINKING)

        elif name in ("ttsstarted", "tts_started", "speaking"):
            self.stage_active = "TTS"
            self.stage_done.add("LLM")
            self.set_state(State.SPEAKING)

        elif name in ("speakstarted",):
            self.stage_active = "SPEAK"
            self.stage_done.add("TTS")

        elif name in ("userinterrupted", "interrupt", "barge_in"):
            # Immediately update state, cancel active visual/audio state.
            self._reset_turn()
            self.set_state(State.IDLE)
            self._emit("action", None, "USER_INTERRUPTED")

        elif name in ("turncomplete", "turn_complete", "idle"):
            self._reset_turn()
            self.set_state(State.IDLE)

        elif name in ("constructstarted", "construct_started", "building"):
            self.prev_state = self.state
            self.stage_active = "LLM"
            self.set_state(State.BUILDING)

        elif name in ("constructcompleted", "construct_completed"):
            self.stage_done.add("LLM")
            self.set_state(self.prev_state or State.IDLE)

        elif name in ("error", "exception"):
            self.last_error = str(payload.get("msg", payload))[:80]
            self.error_until = time.time() + 3.0
            self.set_state(State.ERROR)

        return changed

    def tick(self):
        """Per-frame maintenance: auto-recover ERROR after its window."""
        if self.state == State.ERROR and time.time() > self.error_until:
            self.set_state(State.IDLE)

    def _reset_turn(self):
        self.stage_active = None
        self.stage_done = set()
        self.stage_failed = set()

    # ── observers ──────────────────────────────────────────────────────
    def observe(self, fn):
        self._listeners.append(fn)

    def _emit(self, kind, old, new):
        for fn in list(self._listeners):
            try:
                fn(kind, old, new)
            except Exception:
                pass
