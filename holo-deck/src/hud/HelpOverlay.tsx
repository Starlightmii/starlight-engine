/**
 * HelpOverlay — discoverability layer. Toggled by "?" key or the ? button.
 * Lists keyboard shortcuts + control buttons so first-time users find features.
 * Pure CSS/DOM, no GPU cost.
 */
import { useEngine } from "../store/useEngine";

const KEYS: { key: string; desc: string }[] = [
  { key: "V", desc: "HOLO mode — full 3D holographic scene" },
  { key: "A", desc: "ASCII mode — retro terminal avatar (zero GPU)" },
  { key: "D", desc: "DEBUG mode — raw event stream" },
  { key: "?", desc: "Toggle this help overlay" },
  { key: "Esc", desc: "Close drawers / help" },
];

const BUTTONS: { icon: string; desc: string }[] = [
  { icon: "MIC TEST", desc: "Fire a synthetic wake to see the pipeline light up" },
  { icon: "STOP", desc: "Stop current TTS playback (barge-in)" },
  { icon: "PERSONA", desc: "Force-switch active persona" },
  { icon: "MEMORY", desc: "Search the Starlight memory vault" },
  { icon: "SETTINGS", desc: "Hot-reload engine toggles (master.yaml)" },
];

export default function HelpOverlay({ onClose }: { onClose: () => void }) {
  const persona = useEngine((s) => s.persona);

  return (
    <div
      onClick={onClose}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 150,
        background: "rgba(3, 5, 10, 0.82)",
        backdropFilter: "blur(8px)",
        display: "grid",
        placeItems: "center",
        cursor: "pointer",
      }}
    >
      <div
        className="holo-panel glow-border"
        onClick={(e) => e.stopPropagation()}
        style={{ width: "min(560px, 90vw)", cursor: "default", padding: "22px 26px" }}
      >
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            marginBottom: 16,
          }}
        >
          <span
            style={{
              fontFamily: "var(--font-head)",
              fontSize: 14,
              fontWeight: 700,
              letterSpacing: "0.12em",
              color: "var(--text)",
            }}
          >
            HOLO-DECK CONTROLS
          </span>
          <button className="holo-btn" onClick={onClose} style={{ padding: "4px 12px" }}>
            ✕
          </button>
        </div>

        <div className="mlabel" style={{ marginBottom: 10 }}>
          KEYBOARD
        </div>
        {KEYS.map((k) => (
          <div
            key={k.key}
            style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 7 }}
          >
            <span
              className="data tabular"
              style={{
                width: 44,
                textAlign: "center",
                padding: "3px 0",
                border: "1px solid var(--panel-border-strong)",
                borderRadius: 7,
                background: "rgba(255,255,255,0.04)",
                color: "var(--text)",
                fontSize: 11,
              }}
            >
              {k.key}
            </span>
            <span className="data t2" style={{ fontSize: 11, fontFamily: "var(--font-body)" }}>
              {k.desc}
            </span>
          </div>
        ))}

        <div className="mlabel" style={{ margin: "18px 0 10px" }}>
          COMMAND STRIP
        </div>
        {BUTTONS.map((b) => (
          <div
            key={b.icon}
            style={{ display: "flex", alignItems: "baseline", gap: 12, marginBottom: 7 }}
          >
            <span className="data" style={{ width: 110, color: "var(--primary)", fontSize: 10, fontWeight: 600 }}>
              {b.icon}
            </span>
            <span className="data t2" style={{ fontSize: 11, fontFamily: "var(--font-body)" }}>
              {b.desc}
            </span>
          </div>
        ))}

        <div
          className="mlabel t3"
          style={{ marginTop: 18, textAlign: "center", fontSize: 8 }}
        >
          ACTIVE PERSONA: {persona.toUpperCase()} · CLICK OUTSIDE OR PRESS ESC TO CLOSE
        </div>
      </div>
    </div>
  );
}
