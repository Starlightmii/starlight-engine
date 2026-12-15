/**
 * BOOT SEQUENCE (§6) — 2.5s, skippable (any key / click).
 * Interface loading animation; live panels report actual service health.
 */
import { useEffect, useRef, useState } from "react";

const LINES = [
  "STARLIGHT INTERFACE",
  "opening local workspace",
  "loading visual components",
  "reading service status",
  "assembling interface",
];

export default function Boot({ onDone }: { onDone: () => void }) {
  const [shown, setShown] = useState<string[]>([]);
  const [done, setDone] = useState(false);
  const completion = useRef(onDone);
  completion.current = onDone;

  useEffect(() => {
    let i = 0, completed = false;
    let finishTimer: ReturnType<typeof setTimeout> | undefined;
    const finish = () => { if (!completed) { completed=true; setDone(true); completion.current(); } };
    const t = setInterval(() => {
      i++;
      setShown(LINES.slice(0, i));
      if (i >= LINES.length) {
        clearInterval(t);
        finishTimer = setTimeout(finish, 400);
      }
    }, 450); // 5 lines × 450ms ≈ 2.25s + handoff ≈ 2.5s

    const skip = () => { clearInterval(t); clearTimeout(finishTimer); finish(); };
    window.addEventListener("keydown", skip);
    window.addEventListener("pointerdown", skip);
    return () => {
      clearInterval(t);
      clearTimeout(finishTimer);
      window.removeEventListener("keydown", skip);
      window.removeEventListener("pointerdown", skip);
    };
  }, []);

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
