/**
 * CoreHint — P1 interaction hint. Fades in after boot, fades out after 5s
 * (or on first interaction). "drag to spin · click to pulse · double-click
 * to swap".
 */
import { useEffect, useState } from "react";
import { useEngine } from "../store/useEngine";

export default function CoreHint() {
  const booted = useEngine((s) => s.booted);
  const [visible, setVisible] = useState(false);
  const [gone, setGone] = useState(false);

  useEffect(() => {
    if (!booted || gone) return;
    const show = setTimeout(() => setVisible(true), 800);
    const hide = setTimeout(() => setVisible(false), 5800);
    // any pointer interaction dismisses it early
    const dismiss = () => setVisible(false);
    window.addEventListener("pointerdown", dismiss, { once: true });
    return () => {
      clearTimeout(show);
      clearTimeout(hide);
      window.removeEventListener("pointerdown", dismiss);
    };
  }, [booted, gone]);

  useEffect(() => {
    if (!visible && booted) {
      const t = setTimeout(() => setGone(true), 600);
      return () => clearTimeout(t);
    }
  }, [visible, booted]);

  if (!booted || gone) return null;
  return (
    <div
      style={{
        position: "absolute",
        left: "50%",
        bottom: "18%",
        transform: "translateX(-50%)",
        fontFamily: "'Orbitron', monospace",
        fontSize: 10,
        letterSpacing: "0.18em",
        color: "rgba(196,181,253,0.55)",
        textTransform: "uppercase",
        pointerEvents: "none",
        opacity: visible ? 1 : 0,
        transition: "opacity 600ms ease",
        textShadow: "0 0 12px rgba(139,92,246,0.4)",
        whiteSpace: "nowrap",
        zIndex: 5,
      }}
    >
      drag to spin · click to pulse · double-click to swap
    </div>
  );
}
