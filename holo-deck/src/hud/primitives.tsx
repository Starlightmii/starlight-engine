/**
 * Shared HUD primitives — consistent FUI panel shell + data-tick flash hook.
 * Panel: corner brackets, persona hairline, optional scan-sweep on refresh.
 */
import { useEffect, useRef, useState, type ReactNode } from "react";

/** Flash a value briefly when it changes (FUI "data tick" tied to events). */
export function useDataTick<T>(value: T, deps: unknown[]): boolean {
  const [tick, setTick] = useState(false);
  const prev = useRef(value);
  useEffect(() => {
    if (prev.current !== value) {
      prev.current = value;
      setTick(true);
      const t = setTimeout(() => setTick(false), 460);
      return () => clearTimeout(t);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return tick;
}

export function Panel({
  title,
  right,
  children,
  sweep = false,
  style,
}: {
  title: string;
  right?: ReactNode;
  children: ReactNode;
  sweep?: boolean;
  style?: React.CSSProperties;
}) {
  return (
    <div className="holo-panel" style={{ width: "100%", overflow: "hidden", ...style }}>
      {sweep && <div className="scan-sweep" />}
      <div
        className="mlabel"
        style={{
          color: "var(--text-faint)",
          marginBottom: 12,
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
        }}
      >
        <span>{title}</span>
        {right}
      </div>
      {children}
    </div>
  );
}

/** Segmented gauge bar with optional threshold tick + alert color. */
export function Gauge({
  value,
  max,
  threshold,
  alert = false,
  height = 6,
  color,
}: {
  value: number;
  max: number;
  threshold?: number;
  alert?: boolean;
  height?: number;
  color?: string;
}) {
  const pct = Math.min(100, Math.max(0, (value / max) * 100));
  const thPct = threshold != null ? Math.min(100, (threshold / max) * 100) : null;
  return (
    <div className="bar-track" style={{ position: "relative", height, flex: 1 }}>
      <div
        className="bar-fill"
        style={{
          width: `${pct}%`,
          background: alert
            ? "linear-gradient(90deg, #b91c1c, var(--alert))"
            : color ?? undefined,
        }}
      />
      {thPct != null && (
        <div
          style={{
            position: "absolute",
            left: `${thPct}%`,
            top: -2,
            bottom: -2,
            width: 1,
            background: "rgba(255,255,255,0.45)",
          }}
        />
      )}
    </div>
  );
}
