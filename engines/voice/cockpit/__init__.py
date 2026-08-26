"""MOONLIGHT OS / STARLIGHT VOICE — cockpit package.

A polished terminal-native realtime AI cockpit. This package separates the
five concepts that were previously mixed together:

    MODE    = ASCII | WAVE | HOLO | CONSTRUCT   (how the core is drawn)
    STATE   = IDLE | LISTENING | THINKING | SPEAKING | BUILDING | ERROR | PAUSED
    SCENE   = CORE | SPACE | CONSTRUCT | DIAGNOSTIC | CUSTOM  (what is shown)
    PERSONA = MOONLIGHT | ZERO_TWO | NONE       (identity / palette / motion)
    QUALITY = AUTO | LOW | MEDIUM | HIGH | ULTRA (render budget)

All renderers share one pipeline:
    Scene -> Entity/Persona -> Visual Field -> Renderer -> Terminal
"""
