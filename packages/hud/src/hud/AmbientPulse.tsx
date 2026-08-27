/**
 * AmbientPulse — the room breathes with her voice AND wears her colors.
 *
 * One rAF loop, zero React re-renders, writes CSS variables straight to
 * documentElement:
 *   --grid-alpha  — grid brightness follows the live audio envelope
 *   --grid        — grid line color tinted by persona (green / red)
 *   --grid-pos    — grid drifts slowly while she's THINKING (working),
 *                   like data flowing past; still when calm
 *
 * body::before consumes all three.
 */
import { useEffect } from "react";
import { useHolo } from "../store/holo";

// persona grid tints (low-alpha versions of the theme primaries — green/red,
// matching PERSONA_THEME; previously these were violet/pink, a stale palette)
const GRID_TINT: Record<string, string> = {
  moonlight: "rgba(110, 231, 160, 0.07)",
  zero_two: "rgba(248, 113, 113, 0.07)",
};

export default function AmbientPulse() {
  useEffect(() => {
    let raf = 0;
    let level = 0; // smoothed 0-1
    let drift = 0; // accumulated grid drift (px)
    let lastPersona = "";

    const tick = () => {
      const s = useHolo.getState();

      // persona grid tint — only touch the DOM when persona actually changes
      if (s.persona !== lastPersona) {
        lastPersona = s.persona;
        document.documentElement.style.setProperty(
          "--grid",
          GRID_TINT[s.persona] ?? GRID_TINT.moonlight
        );
      }

      // prefer REAL playback audio_level when fresh, else the mouth envelope.
      // liveLevelTs is EPOCH SECONDS — compare against Date.now()/1000.
      const fresh = Date.now() / 1000 - s.liveLevelTs < 0.5 && s.liveLevelTs > 0;
      const target = fresh ? s.liveLevel : s.mouth;
      // slow attack, slower release — feels like breathing, not strobing
      level += (target - level) * (target > level ? 0.18 : 0.06);

      // grid alpha: base 0.55 (dim) → up to 1.0 with voice
      const alpha = 0.55 + 0.45 * Math.min(1, level);
      document.documentElement.style.setProperty("--grid-alpha", alpha.toFixed(3));

      // grid drift while working — data flowing past her as she thinks
      if (s.phase === "THINKING") {
        drift += 0.35; // px per frame ≈ gentle flow
        document.documentElement.style.setProperty(
          "--grid-pos",
          `0px ${(-drift % 44).toFixed(1)}px`
        );
      }

      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => {
      cancelAnimationFrame(raf);
      document.documentElement.style.removeProperty("--grid-alpha");
      document.documentElement.style.removeProperty("--grid");
      document.documentElement.style.removeProperty("--grid-pos");
    };
  }, []);

  return null;
}
