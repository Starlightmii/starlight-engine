/**
 * StopButton — prominent barge-in control. Uses the PRE-EXISTING engine WS
 * path { type: "stop_tts" } (engine.py: "HOLO-DECK: UI stop button — same
 * path as barge-in"). Cuts TTS + publishes UserInterrupted → red shockwave.
 * Keyboard: S.
 */
import { useEffect, useState } from "react";
import { useHolo } from "../store/holo";
import { sendWs } from "../net/ws";

export default function StopButton() {
  const speaking = useHolo((s) => s.speaking);
  const phase = useHolo((s) => s.phase);
  const wsConnected = useHolo((s) => s.wsConnected);
  const [fired, setFired] = useState(false);

  const stop = () => {
    if (!wsConnected) return;
    sendWs({ type: "stop_tts" });
    setFired(true);
    setTimeout(() => setFired(false), 600);
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // don't hijack typing in inputs
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      if (e.key === "s" || e.key === "S") stop();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wsConnected]);

  const active = speaking || phase === "SPEAKING";

  return (
    <button
      onClick={stop}
      disabled={!wsConnected}
      className="head-font"
      title="Stop speaking [S]"
      style={{
        fontSize: 12, letterSpacing: "0.04em", padding: "8px 18px",
        background: fired ? "rgba(239,68,68,0.25)" : active ? "rgba(239,68,68,0.12)" : "rgba(239,68,68,0.05)",
        border: `1px solid ${active || fired ? "var(--alert)" : "var(--glass-border)"}`,
        color: active || fired ? "var(--alert)" : "var(--text-dim)",
        cursor: wsConnected ? "pointer" : "not-allowed",
        boxShadow: active ? "0 2px 12px rgba(239,68,68,0.25)" : undefined,
        opacity: wsConnected ? 1 : 0.4,
      }}
    >
      ■ STOP
    </button>
  );
}
