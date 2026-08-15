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
  { icon: "◉ WAKE TEST", desc: "Fire a synthetic wake to see the pipeline light up" },
  { icon: "⏹ STOP", desc: "Stop current TTS playback (barge-in)" },
  { icon: "⬡ PERSONA", desc: "Force-switch active persona" },
  { icon: "◈ MEMORY", desc: "Search the Starlight memory vault" },
  { icon: "⚙ SETTINGS", desc: "Hot-reload engine toggles (master.yaml)" },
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
            className="text-glow"
            style={{
              fontFamily: "var(--font-head)",
              fontSize: 14,
              letterSpacing: "0.28em",
              color: "var(--highlight)",
            }}
          >
            HOLO-DECK CONTROLS
          </span>
          <button className="holo-btn" onClick={onClose} style={{ padding: "3px 10px" }}>
            ✕
          </button>
        </div>

        <div className="mlabel" style={{ color: "var(--primary)", marginBottom: 8 }}>
          ▸ KEYBOARD
        </div>
        {KEYS.map((k) => (
          <div
            key={k.key}
            style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 6 }}
          >
            <span
              className="data tabular"
              style={{
                width: 40,
                textAlign: "center",
                padding: "2px 0",
                border: "1px solid var(--panel-border)",
                clipPath: "polygon(4px 0, 100% 0, 100% calc(100% - 4px), calc(100% - 4px) 100%, 0 100%, 0 4px)",
                color: "var(--highlight)",
                fontSize: 11,
              }}
            >
              {k.key}
            </span>
            <span className="data t2" style={{ fontSize: 11 }}>
              {k.desc}
            </span>
          </div>
        ))}

        <div className="mlabel" style={{ color: "var(--primary)", margin: "16px 0 8px" }}>
          ▸ COMMAND STRIP
        </div>
        {BUTTONS.map((b) => (
          <div
            key={b.icon}
            style={{ display: "flex", alignItems: "baseline", gap: 12, marginBottom: 6 }}
          >
            <span className="data" style={{ width: 110, color: "var(--primary)", fontSize: 10 }}>
              {b.icon}
            </span>
            <span className="data t2" style={{ fontSize: 11 }}>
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
