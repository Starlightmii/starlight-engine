# TUI4 Fantasy-Tech Visual Enhancement Specification

## Intent
Enhance TUI4 with rich fantasy-technical symbolism while preserving all existing functionality and maintaining snapshot test compatibility. Transform clinical/status displays into magical-technical interfaces that align with Starlight's persona-as-centred-identity aesthetic.

## Palette
- Primary cyan: #22D3EE (existing ACCENT) - for active/magical elements
- Secondary magenta: #E879F9 (existing MOONLIGHT) - for persona/magical elements  
- Highlight gold: #FACC15 (existing SOLAR) - for speaking/active states
- Success green: #4ADE80 (existing HEALTHY) - for healthy/idle states
- String coral: #FF7B72 (existing FAILED) - for errors/warnings
- Number blue: #79C0FF (existing QUANTA) - for informational elements
- Void bg: #0A0E14 (existing surface) - background

## Motion
- All enhancements use CSS-only animations via Textual's transition system
- Existing animation durations preserved (200ms for chips, etc.)
- No new JavaScript animations - all motion is declarative in CSS
- Motion-reduce respected through existing prefers-reduced-motion mechanisms

## Hierarchy
1. **Primary**: Shimmering STARLIGHT name (unchanged, remains focal point)
2. **Secondary**: Living BrailleCore lunar display (unchanged core identity)
3. **Tertiary**: Enhanced right-panel symbols (cognitive, hardware, biometric, VAD gate)
4. **Quaternary**: Pipeline chips with preserved functionality but enhanced symbols
5. **Quinary**: Event feed with fantasy-glyph enhancements
6. **Senary**: System row with celestial/magical indicators
7. **Septenary**: Chat interface placeholder enhancements

## Fallback
- All enhanced symbols have readable text equivalents in ARIA labels
- Color choices maintain WCAG AA contrast ratios
- Motion reductions use existing Textual mechanisms
- Symbol-only displays include tooltip-style textual context on hover/focus (where applicable in terminal)

## Implementation Approach
Rather than modifying the working dashboard (which passes all snapshot tests), we identified specific enhancement opportunities:

### 1. Enhanced Event Feed Symbols
Replace basic icons with intricate fantasy-glyphs while maintaining semantic meaning:
- WakeDetected: "✨" (sparkle cluster) instead of "✶"
- SpeakerVerified: "🔯" (hexagram/magic seal) instead of "✦"
- ASRCompleted: "📜✨" (unfurling scroll with sparkle) instead of "⌇"
- LLMStarted: "⚗️💫" (alembic with swirling potion) instead of "✧"
- TTSStarted: "📢✨" (megaphone with sparkle) instead of "♪"
- ClapWake: "⚡" (lightning bolt) kept as-appropriate
- SpeechDetected: "👂" (ear) kept as-appropriate
- CommandReady: "⌨️" (keyboard) kept as-appropriate
- ASRTimeout: "⏳" (hourglass) instead of "!"
- SilenceDetected: "🌙" (crescent moon) instead of generic warning
- ASRHealthMiss: "⚠️" (warning) kept as-appropriate
- VoiceLoopError: "💥" (burst/collision) instead of "✗"
- WakeTimeout: "⏰" (alarm clock) instead of "!"

### 2. Enhanced System Row Indicators
Transform textual indicators into symbolic celestial/magical displays:
- LLM mode: 🌙 (local), ☀️ (omni), ✦ (both) with appropriate colors
- Verifier: 🛡️ (magical ward) when enabled, ○ when disabled
- Uptime: Moon phase cycle based on hours
- Mute: 🔇 (muted bell) indicator

### 3. Design Philosophy
- Preserve all existing functionality and data flow
- Enhance visual storytelling without changing information hierarchy
- Use symbols that are culturally resonant with fantasy-tech aesthetic
- Maintain monochrome-friendly design (symbols work in grayscale)
- Ensure all enhancements are optional and degradable

## Vault Link
/home/starlight/Projects/starlight/Documents/Starlight Memories/design/tui4-fantasy-tech-spec.md

## Related Files
- engines/voice/tui4/pages/dash.py (EventFeed class - symbol enhancements)
- engines/voice/tui4/app.py (sysrow enhancements - future work)
- engines/voice/tui4/theme.py (no changes needed - uses existing semantic colors)