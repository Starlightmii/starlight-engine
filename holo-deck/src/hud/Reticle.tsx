/**
 * Reticle — targeting brackets around the core, reactive to mode.
 * listening: brackets expand outward (receptive)
 * thinking:  rotating lock ring (processing)
 * talking:   brackets pulse with audio_level
 * CSS/DOM only — zero GPU cost.
 */
import { useEngine } from "../store/useEngine";

export default function Reticle() {
  const mode = useEngine((s) => s.mode);
  const audioLevel = useEngine((s) => s.audioLevel);

  if (mode === "idle") return null;

  const size = mode === "thinking" ? 30 : mode === "listening" ? 36 : 32 + audioLevel * 6;

  return (
    <div
      style={{
        position: "absolute",
        left: "50%",
        top: "50%",
        width: `${size}vmin`,
        height: `${size}vmin`,
        transform: "translate(-50%, -50%)",
        zIndex: 7,
        pointerEvents: "none",
        transition: "width 300ms ease-in-out, height 300ms ease-in-out",
      }}
    >
      {/* 4 targeting brackets */}
      {[0, 90, 180, 270].map((deg) => (
        <div
          key={deg}
          style={{
            position: "absolute",
            inset: 0,
            transform: `rotate(${deg}deg)`,
          }}
        >
          <div
            style={{
              position: "absolute",
              top: 0,
              left: "50%",
              transform: "translateX(-50%)",
              width: 18,
              height: 18,
              borderTop: "1.5px solid color-mix(in srgb, var(--primary) 70%, transparent)",
              borderLeft: "1.5px solid color-mix(in srgb, var(--primary) 70%, transparent)",
              clipPath: "polygon(0 0, 100% 0, 100% 2px, 2px 2px, 2px 100%, 0 100%)",
            }}
          />
        </div>
      ))}

      {/* thinking: rotating lock ring */}
      {mode === "thinking" && (
        <div
          style={{
            position: "absolute",
            inset: "-6%",
            borderRadius: "50%",
            border: "1px dashed color-mix(in srgb, var(--warn) 50%, transparent)",
            animation: "reticle-spin 3.2s linear infinite",
          }}
        />
      )}
    </div>
  );
}
