/**
 * BOOT SEQUENCE (§6) — 2.5s, skippable (any key / click).
 * Typed lines: STARLIGHT OS v0.4 / wake cores…OK / voice cores…OK /
 * biometric gate…ARMED → rings assemble (hand off to the scene).
 */
import { useEffect, useState } from "react";

const LINES = [
  "STARLIGHT OS v0.4",
  "wake cores............OK",
  "voice cores...........OK",
  "biometric gate........ARMED",
  "assembling rings......",
];

export default function Boot({ onDone }: { onDone: () => void }) {
  const [shown, setShown] = useState<string[]>([]);
  const [done, setDone] = useState(false);

  useEffect(() => {
    let i = 0;
    const t = setInterval(() => {
      i++;
      setShown(LINES.slice(0, i));
      if (i >= LINES.length) {
        clearInterval(t);
        setTimeout(() => { setDone(true); onDone(); }, 400);
      }
    }, 450); // 5 lines × 450ms ≈ 2.25s + handoff ≈ 2.5s

    const skip = () => { setDone(true); clearInterval(t); onDone(); };
    window.addEventListener("keydown", skip);
    window.addEventListener("pointerdown", skip);
    return () => {
      clearInterval(t);
      window.removeEventListener("keydown", skip);
      window.removeEventListener("pointerdown", skip);
    };
  }, [onDone]);

  if (done) return null;
  return (
    <div className="boot">
      <pre style={{ color: "var(--text-dim)" }}>
        {shown.map((l, i) => (
          <div key={i} style={{ color: i === 0 ? "var(--text)" : undefined, fontWeight: i === 0 ? 500 : 400 }}>
            {l}
          </div>
        ))}
        <span className="caret">▊</span>
      </pre>
    </div>
  );
}
