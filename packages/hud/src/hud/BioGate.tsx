/**
 * BioGate — biometric voice-print status. Engine emits SpeakerVerified{score}
 * / SpeakerRejected{score}. Shows a small gate badge: green ✓ verified,
 * red ⬡ rejected (hex-lock), dim when idle. Fades after 4s.
 */
import { useEffect, useState } from "react";
import { useHolo } from "../store/holo";

export default function BioGate() {
  const bioState = useHolo((s) => s.bioState);
  const bioScore = useHolo((s) => s.bioScore);
  const bioTs = useHolo((s) => s.bioTs);
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    if (bioState === "idle") return;
    setVisible(true);
    const t = setTimeout(() => setVisible(false), 4000);
    return () => clearTimeout(t);
  }, [bioState, bioTs]);

  if (bioState === "idle" && !visible) return null;

  const ok = bioState === "verified";
  const color = ok ? "var(--ok)" : "var(--alert)";
  const label = ok ? "VOICEPRINT ✓" : "⬡ REJECTED";

  return (
    <div
      className="mono"
      role="status"
      aria-live="polite"
      style={{
        position: "absolute", top: 64, right: 70, zIndex: 35,
        fontSize: 10, letterSpacing: "0.04em", padding: "3px 10px",
        color, border: `1px solid ${color}`,
        background: "rgba(13,18,26,0.75)", backdropFilter: "blur(8px)",
        boxShadow: "0 2px 10px rgba(0,0,0,0.3)",
        opacity: visible ? 1 : 0, transition: "opacity 0.4s",
        display: "flex", alignItems: "center", gap: 6,
      }}
    >
      <span style={{ width: 6, height: 6, borderRadius: "50%", background: color }} />
      {label}{bioScore !== null ? ` · ${bioScore.toFixed(2)}` : ""}
    </div>
  );
}
