/**
 * Sparkline — tiny inline trend graph (SVG polyline). Pure presentational;
 * fed a number[] series. Used to turn snapshot metrics (VRAM, latency, wake
 * RMS) into living trend lines. Zero deps, ~1KB.
 */
export default function Sparkline({
  data,
  width = 120,
  height = 26,
  color = "var(--cyan)",
  fill = true,
  min,
  max,
  label,
}: {
  data: number[];
  width?: number;
  height?: number;
  color?: string;
  fill?: boolean;
  min?: number;
  max?: number;
  /** accessible description, e.g. "VRAM trend, latest 4120 MiB" */
  label?: string;
}) {
  if (!data || data.length < 2) {
    return <svg width={width} height={height} style={{ display: "block" }} />;
  }

  const lo = min ?? Math.min(...data);
  const hi = max ?? Math.max(...data);
  const range = hi - lo || 1;
  const pad = 2;

  const pts = data.map((v, i) => {
    const x = (i / (data.length - 1)) * (width - pad * 2) + pad;
    const y = height - pad - ((v - lo) / range) * (height - pad * 2);
    return [x, y] as const;
  });

  const line = pts.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  const area = `${pad},${height - pad} ${line} ${width - pad},${height - pad}`;

  return (
    <svg
      width={width}
      height={height}
      role="img"
      aria-label={label ?? "trend sparkline"}
      style={{ display: "block" }}
    >
      {fill && <polygon points={area} fill={color} opacity={0.12} />}
      <polyline points={line} fill="none" stroke={color} strokeWidth={1.2} opacity={0.9} />
      {/* latest point dot */}
      <circle cx={pts[pts.length - 1][0]} cy={pts[pts.length - 1][1]} r={1.8} fill={color} />
    </svg>
  );
}
