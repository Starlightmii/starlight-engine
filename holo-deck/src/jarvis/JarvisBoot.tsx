/**
 * JarvisBoot — 2.5s typed boot, skippable on click (§5).
 * "STARLIGHT OS v0.4" / "wake cores… OK" / "voice cores… OK" /
 * "biometric gate… ARMED" → rings assemble around core.
 */
import { useEffect, useState } from "react";
import { useEngine } from "../store/useEngine";

const LINES = [
  "STARLIGHT OS v0.4",
  "wake cores… OK",
  "voice cores… OK",
  "biometric gate… ARMED",
];

export default function JarvisBoot() {
  const setBooted = useEngine((s) => s.setBooted);
  const [count, setCount] = useState(0);
  const [fading, setFading] = useState(false);
  const [gone, setGone] = useState(false);

  const finish = () => {
    setFading(true);
    setTimeout(() => {
      setGone(true);
      setBooted(true);
    }, 650);
  };

  useEffect(() => {
    if (gone) return;
    if (count >= LINES.length) {
      const t = setTimeout(finish, 400);
      return () => clearTimeout(t);
    }
    const t = setTimeout(() => setCount((c) => c + 1), 520);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [count, gone]);

  if (gone) return null;

  return (
    <div
      onClick={finish}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 200,
        background: "#02040a",
        display: "grid",
        placeItems: "center",
        cursor: "pointer",
        opacity: fading ? 0 : 1,
        transition: "opacity 600ms ease",
      }}
    >
      <div style={{ width: "min(520px, 84vw)" }}>
        <div
          className="text-glow"
          style={{
            fontFamily: "var(--font-head)",
            fontSize: 13,
            letterSpacing: "0.4em",
            color: "var(--primary)",
            marginBottom: 22,
          }}
        >
          ▸ BOOT SEQUENCE
        </div>
        {LINES.slice(0, count).map((l, i) => (
          <div
            key={i}
            className="row-in"
            style={{
              fontFamily: "var(--font-mono)",
              fontSize: 13,
              lineHeight: 2.1,
              color: l.includes("ARMED") ? "var(--warn)" : "var(--text)",
              opacity: 0.92,
            }}
          >
            {l}
            {i === count - 1 && (
              <span className="cursor-blink" style={{ color: "var(--primary)", marginLeft: 6 }}>▊</span>
            )}
          </div>
        ))}
        <div
          className="mlabel t3"
          style={{ marginTop: 26, fontSize: 9, textAlign: "center" }}
        >
          CLICK TO SKIP
        </div>
      </div>
    </div>
  );
}
