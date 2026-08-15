/**
 * SettingsDrawer — GET/POST /toggles (§6/P6). Slide-in panel from the right,
 * opened via ⚙ button in ControlsBar. Shows master.yaml toggles as switches,
 * providers as read-only rows (except llm mode).
 */
import { useEffect, useState } from "react";
import { useEngine } from "../store/useEngine";
import { fetchToggles, postToggle } from "../net/engineSocket";

export default function SettingsDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  const toggles = useEngine((s) => s.toggles);
  const [busy, setBusy] = useState<string | null>(null);

  useEffect(() => {
    if (open) void fetchToggles();
  }, [open]);

  const flip = async (key: string, value: unknown) => {
    setBusy(key);
    await postToggle(key, value);
    setBusy(null);
  };

  const boolKeys = Object.entries(toggles).filter(([, v]) => typeof v === "boolean");
  const otherKeys = Object.entries(toggles).filter(([, v]) => typeof v !== "boolean");

  return (
    <div
      style={{
        position: "fixed",
        top: 0,
        right: 0,
        bottom: 0,
        width: 300,
        zIndex: 100,
        transform: open ? "translateX(0)" : "translateX(105%)",
        transition: "transform 220ms ease",
        background: "rgba(8, 12, 22, 0.96)",
        borderLeft: "1px solid var(--panel-border)",
        padding: "16px 18px",
        overflowY: "auto",
        backdropFilter: "blur(8px)",
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
        <span className="mlabel" style={{ color: "var(--primary)", fontSize: 11 }}>▸ SETTINGS — master.yaml</span>
        <button className="holo-btn" onClick={onClose}>✕</button>
      </div>

      <div className="mlabel" style={{ marginBottom: 6 }}>TOGGLES</div>
      {boolKeys.map(([k, v]) => (
        <div key={k} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "5px 0", borderBottom: "1px solid rgba(255,255,255,0.04)" }}>
          <span className="data" style={{ fontSize: 11 }}>{k}</span>
          <button
            className={`holo-btn ${v ? "active" : ""}`}
            style={{ opacity: busy === k ? 0.4 : 1, minWidth: 44 }}
            onClick={() => flip(k, !v)}
          >
            {v ? "ON" : "OFF"}
          </button>
        </div>
      ))}

      <div className="mlabel" style={{ margin: "14px 0 6px" }}>PROVIDERS</div>
      {otherKeys.map(([k, v]) => (
        <div key={k} style={{ display: "flex", justifyContent: "space-between", padding: "4px 0", borderBottom: "1px solid rgba(255,255,255,0.04)" }}>
          <span className="data" style={{ fontSize: 10, color: "var(--text-dim)" }}>{k}</span>
          <span className="data" style={{ fontSize: 10, color: k === "llm" ? "var(--highlight)" : "var(--text)" }}>
            {String(v)}
          </span>
        </div>
      ))}

      <div className="mlabel" style={{ marginTop: 14, fontSize: 8, color: "var(--text-dim)" }}>
        HOT-RELOAD · PERSISTS TO config/master.yaml
      </div>
    </div>
  );
}
