/**
 * OfflineBanner — mission-critical failure state (signal tier 1).
 * When the engine health check fails, the HUD shows stale data — this banner
 * makes that unmistakable instead of a quiet tier-3 "ENG DOWN" label.
 * Auto-dismisses when /health recovers.
 */
import { useEffect, useState } from "react";
import { useEngine } from "../store/useEngine";

export default function OfflineBanner() {
  const engineUp = useEngine((s) => s.engineUp);
  const conn = useEngine((s) => s.conn);
  const [downSince, setDownSince] = useState<number | null>(null);

  useEffect(() => {
    if (!engineUp && downSince == null) setDownSince(Date.now());
    if (engineUp && downSince != null) setDownSince(null);
  }, [engineUp, downSince]);

  // debounce: only show after 2s of confirmed downtime (avoid flash on
  // a single slow /health poll)
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    if (downSince == null) {
      setVisible(false);
      return;
    }
    const t = setTimeout(() => setVisible(true), 2000);
    return () => clearTimeout(t);
  }, [downSince]);

  if (!visible) return null;

  const downFor = downSince ? Math.round((Date.now() - downSince) / 1000) : 0;

  return (
    <div
      style={{
        position: "fixed",
        top: 56,
        left: "50%",
        transform: "translateX(-50%)",
        zIndex: 120,
        display: "flex",
        alignItems: "center",
        gap: 14,
        padding: "12px 24px",
        background: "rgba(40, 8, 10, 0.92)",
        border: "1px solid color-mix(in srgb, var(--alert) 60%, transparent)",
        borderRadius: 14,
        boxShadow: "0 8px 32px rgba(239, 68, 68, 0.25)",
        backdropFilter: "blur(14px)",
      }}
    >
      <span
        className="dot-breathe"
        style={{
          width: 10,
          height: 10,
          borderRadius: "50%",
          background: "var(--alert)",
          boxShadow: "0 0 10px var(--alert)",
        }}
      />
      <div>
        <div
          className="text-glow-alert"
          style={{
            fontFamily: "var(--font-head)",
            fontSize: 13,
            letterSpacing: "0.3em",
            color: "var(--alert)",
          }}
        >
          ENGINE OFFLINE
        </div>
        <div className="data tabular" style={{ fontSize: 9, color: "var(--text-dim)", marginTop: 2 }}>
          starlight-engine :8771 unreachable · down {downFor}s · link {conn.toUpperCase()} ·
          readouts stale — auto-reconnect active
        </div>
      </div>
    </div>
  );
}
