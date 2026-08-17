/**
 * ViewportFrame — camera-viewfinder framing for the central 3D viewport.
 * Corner brackets + edge ticks + bottom status label (FUI reticle language).
 * Pure CSS/DOM — zero GPU cost. Reacts to avatar mode.
 */
import { useEngine } from "../store/useEngine";

const MODE_LABEL: Record<string, string> = {
  idle: "CORE STABLE",
  listening: "INPUT CAPTURE",
  thinking: "COGNITION ACTIVE",
  talking: "OUTPUT STREAM",
};

function Corner({ pos }: { pos: "tl" | "tr" | "bl" | "br" }) {
  const size = 26;
  const base: React.CSSProperties = {
    position: "absolute",
    width: size,
    height: size,
    borderColor: "color-mix(in srgb, var(--primary) 55%, transparent)",
    borderStyle: "solid",
    borderWidth: 0,
    transition: "border-color 240ms ease-in-out",
  };
  const p: Record<string, React.CSSProperties> = {
    tl: { top: 0, left: 0, borderTopWidth: 1.5, borderLeftWidth: 1.5 },
    tr: { top: 0, right: 0, borderTopWidth: 1.5, borderRightWidth: 1.5 },
    bl: { bottom: 0, left: 0, borderBottomWidth: 1.5, borderLeftWidth: 1.5 },
    br: { bottom: 0, right: 0, borderBottomWidth: 1.5, borderRightWidth: 1.5 },
  };
  return <div style={{ ...base, ...p[pos] }} />;
}

export default function ViewportFrame() {
  const mode = useEngine((s) => s.mode);
  const persona = useEngine((s) => s.persona);
  const audioLevel = useEngine((s) => s.audioLevel);

  const active = mode !== "idle";

  return (
    <div
      style={{
        position: "absolute",
        inset: "12% 22%",
        zIndex: 8,
        pointerEvents: "none",
        opacity: active ? 0.95 : 0.5,
        transition: "opacity 240ms ease-in-out",
      }}
    >
      <Corner pos="tl" />
      <Corner pos="tr" />
      <Corner pos="bl" />
      <Corner pos="br" />

      {/* edge ticks — top & bottom center */}
      {(["top", "bottom"] as const).map((edge) => (
        <div
          key={edge}
          style={{
            position: "absolute",
            [edge]: -1,
            left: "50%",
            transform: "translateX(-50%)",
            display: "flex",
            gap: 6,
          }}
        >
          {[10, 22, 10].map((w, i) => (
            <div
              key={i}
              style={{
                width: w,
                height: 1.5,
                background: "color-mix(in srgb, var(--primary) 45%, transparent)",
              }}
            />
          ))}
        </div>
      ))}

      {/* bottom status label — the "Digicom" anchor */}
      <div
        style={{
          position: "absolute",
          bottom: -24,
          left: "50%",
          transform: "translateX(-50%)",
          display: "flex",
          alignItems: "center",
          gap: 10,
          whiteSpace: "nowrap",
        }}
      >
        <span className="mlabel" style={{ fontSize: 8, color: "var(--text-faint)" }}>
          CORE://{persona.toUpperCase()}
        </span>
        <span
          className="data tabular"
          style={{
            fontSize: 9,
            letterSpacing: "0.2em",
            color: active ? "var(--primary)" : "var(--text-faint)",
          }}
        >
          {MODE_LABEL[mode] ?? MODE_LABEL.idle}
        </span>
        {mode === "talking" && (
          <span className="data tabular" style={{ fontSize: 9, color: "var(--ok)" }}>
            ∿ {(audioLevel * 100).toFixed(0)}%
          </span>
        )}
      </div>
    </div>
  );
}
