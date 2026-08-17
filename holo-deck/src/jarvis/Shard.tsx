/**
 * Shard — floating glass shard primitive (§0, §3).
 * rgba(10,20,40,0.25) fill, 1px glow border, corner brackets ONLY.
 * Tiny floating readouts — never boxes, never opaque.
 */
import type { ReactNode } from "react";

export default function Shard({
  children,
  style,
  className = "",
}: {
  children: ReactNode;
  style?: React.CSSProperties;
  className?: string;
}) {
  return (
    <div className={`holo-panel ${className}`} style={{ padding: "10px 14px", ...style }}>
      {children}
    </div>
  );
}
