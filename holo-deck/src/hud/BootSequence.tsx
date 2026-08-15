/**
 * BootSequence — 2.5s typed boot lines then fade (§5).
 */
import { useEffect, useState } from "react";
import { useEngine } from "../store/useEngine";

const BOOT_LINES = [
  "[0.00] STARLIGHT ENGINE v0.4 — HOLO-DECK INIT",
  "[0.21] wake detectors ......... moonlight 0.30 / zero_two 0.15  OK",
  "[0.54] ASR stream ............. nemotron-3.5 0.6B fp16 :8765    OK",
  "[0.87] speaker verify ......... eres2net embedding gate         OK",
  "[1.21] TTS .................... gpt-sovits fp16 qiqi+mi :9880   OK",
  "[1.58] LLM router ............. omnirouter :20128 + local :8081 OK",
  "[1.94] event bus .............. ws://127.0.0.1:8771/ws          OK",
  "[2.30] ALL SYSTEMS NOMINAL — WELCOME BACK, STARLIGHT",
];

export default function BootSequence() {
  const setBooted = useEngine((s) => s.setBooted);
  const [visible, setVisible] = useState(BOOT_LINES.length > 0);
  const [lines, setLines] = useState<string[]>([]);
  const [fading, setFading] = useState(false);

  useEffect(() => {
    let i = 0;
    const iv = setInterval(() => {
      i += 1;
      setLines(BOOT_LINES.slice(0, i));
      if (i >= BOOT_LINES.length) {
        clearInterval(iv);
        setTimeout(() => setFading(true), 350);
        setTimeout(() => {
          setVisible(false);
          setBooted(true);
        }, 900);
      }
    }, 280);
    return () => clearInterval(iv);
  }, [setBooted]);

  if (!visible) return null;

  return (
    <div
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 200,
        background: "#05070d",
        display: "grid",
        placeItems: "center",
        opacity: fading ? 0 : 1,
        transition: "opacity 600ms ease",
      }}
    >
      <div style={{ width: "min(640px, 86vw)" }}>
        <div
          className="mlabel"
          style={{ marginBottom: 18, color: "var(--primary)", fontSize: 11 }}
        >
          ▸ BOOT SEQUENCE
        </div>
        {lines.map((l, idx) => (
          <div
            key={idx}
            className={`data row-in ${l.includes("OK") ? "" : "t1"}`}
            style={{
              fontSize: 12,
              lineHeight: 1.9,
              color: l.includes("OK") ? "var(--text)" : "var(--highlight)",
              opacity: 0.92,
            }}
          >
            {l}
            {idx === lines.length - 1 && <span className="cursor-blink" style={{ color: "var(--primary)" }}>▊</span>}
          </div>
        ))}
        <div className="bar-track" style={{ marginTop: 20 }}>
          <div
            className="bar-fill"
            style={{ width: `${(lines.length / BOOT_LINES.length) * 100}%` }}
          />
        </div>
      </div>
    </div>
  );
}
