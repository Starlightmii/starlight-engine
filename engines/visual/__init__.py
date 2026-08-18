"""Starlight Visual Core — realtime visual engine for the AI runtime.

Architecture (docs/TUI_SPEC.md Part B):
    REALTIME connects PERSONA · HUD · WORLD
    EVENT BUS ← MIC / ASR / LLM / TTS / TOOLS / SYSTEM
    TERMINAL RENDERER: Kitty/Sixel → Braille → half-block → ASCII

Persona is a PLUGIN (palette + motion style + scene overrides),
not the architecture. The engine renders her live state procedurally.

Modules:
    canvas.py     — BrailleCanvas / HalfBlockCanvas (dot-addressable cells)
    primitives.py — LINE ARC RING WAVE PARTICLES GAUGE SCANNER FIELD
    scenes.py     — scene engine: BOOT IDLE LISTENING THINKING SPEAKING ERROR
    bus.py        — EventBus→visual-event adapter (polls :8760)
    personas.py   — persona modules (moonlight, zero_two)
    core.py       — capability detection + fullscreen app (`starlight core`)
"""
