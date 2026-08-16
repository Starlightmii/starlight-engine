/**
 * HeroStatus — the dominant focal point. A large glowing status word under
 * the holographic core, with a live sub-line. This is what makes it feel like
 * a presence, not a dashboard. Pure CSS/DOM, zero GPU.
 */
import { useEngine } from "../store/useEngine";

const HERO: Record<string, { word: string; sub: string; color: string }> = {
  idle: { word: "STANDBY", sub: "systems nominal · awaiting voice", color: "var(--text-dim)" },
  listening: { word: "LISTENING", sub: "audio capture active", color: "#5ec8ff" },
  thinking: { word: "PROCESSING", sub: "neural inference running", color: "var(--warn)" },
  talking: { word: "RESPONDING", sub: "voice synthesis live", color: "var(--ok)" },
};

export default function HeroStatus() {
  const mode = useEngine((s) => s.mode);
  const persona = useEngine((s) => s.persona);
  const h = HERO[mode] ?? HERO.idle;
  const active = mode !== "idle";

  return (
    <div
      style={{
        position: "absolute",
        left: "50%",
        bottom: "16%",
        transform: "translateX(-50%)",
        textAlign: "center",
        zIndex: 12,
        pointerEvents: "none",
        userSelect: "none",
      }}
    >
      <div
        className={active ? "mode-pulse" : undefined}
        style={{
          fontFamily: "var(--font-head)",
          fontSize: "clamp(28px, 4.2vmin, 46px)",
          fontWeight: 700,
          letterSpacing: "0.42em",
          textIndent: "0.42em",
          color: h.color,
          textShadow: `0 0 18px ${h.color}, 0 0 46px color-mix(in srgb, ${h.color} 55%, transparent)`,
          lineHeight: 1,
          whiteSpace: "nowrap",
        }}
      >
        {h.word}
      </div>
      <div
        style={{
          marginTop: 10,
          fontFamily: "var(--font-mono)",
          fontSize: 12,
          letterSpacing: "0.3em",
          textIndent: "0.3em",
          textTransform: "uppercase",
          color: "var(--text-dim)",
        }}
      >
        {h.sub}
      </div>
      {/* luminous underline */}
      <div
        style={{
          margin: "12px auto 0",
          height: 2,
          width: active ? "70%" : "38%",
          background: `linear-gradient(90deg, transparent, ${h.color}, transparent)`,
          boxShadow: `0 0 12px ${h.color}`,
          transition: "width 300ms cubic-bezier(0.22,1,0.36,1)",
        }}
      />
      <div
        style={{
          marginTop: 8,
          fontFamily: "var(--font-mono)",
          fontSize: 10,
          letterSpacing: "0.5em",
          textIndent: "0.5em",
          color: "var(--text-faint)",
        }}
      >
        {persona === "zero_two" ? "ZERO TWO · ONLINE" : "MOONLIGHT · ONLINE"}
      </div>
    </div>
  );
}
