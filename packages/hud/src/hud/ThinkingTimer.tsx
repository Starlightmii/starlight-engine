/**
 * ThinkingTimer — perceived-latency surfacing (LiveKit Agents UI pattern).
 * Shows elapsed seconds while phase=THINKING so the wait feels acknowledged,
 * not frozen. Driven by store.thinkingSince (set on LLMStarted, cleared on
 * first token / TTS / interrupt / turn complete).
 */
import { useEffect, useState } from "react";
import { useHolo } from "../store/holo";

export default function ThinkingTimer() {
  const thinkingSince = useHolo((s) => s.thinkingSince);
  const phase = useHolo((s) => s.phase);
  const [elapsed, setElapsed] = useState(0);

  useEffect(() => {
    if (thinkingSince === null) { setElapsed(0); return; }
    const iv = setInterval(() => {
      setElapsed(Date.now() / 1000 - thinkingSince);
    }, 100);
    return () => clearInterval(iv);
  }, [thinkingSince]);

  const active = thinkingSince !== null && phase === "THINKING";
  if (!active) return null;

  const slow = elapsed > 4;
  return (
    <div
      className="mono"
      role="status"
      aria-live="off" /* the 100Hz ticking must NOT be announced; only state changes matter */
      aria-label={slow ? "still thinking, taking longer than usual" : "thinking"}
      style={{
        position: "absolute", top: 64, left: "50%", transform: "translateX(-50%)",
        zIndex: 35, fontSize: 12, letterSpacing: "0.03em",
        color: slow ? "var(--warn)" : "var(--cyan)",
        fontWeight: slow ? 550 : 500,
        display: "flex", alignItems: "center", gap: 8,
      }}
    >
      <span className="caret">◌</span>
      THINKING {elapsed.toFixed(1)}s
    </div>
  );
}
