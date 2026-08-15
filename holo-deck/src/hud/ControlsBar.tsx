/**
 * ControlsBar — bottom command strip (§5).
 * mode switch · GPU on/off · stop · force persona · mic test · UI mode [HOLO|ASCII|DEBUG]
 */
import { useEngine } from "../store/useEngine";
import { postToggle, sendWsCommand } from "../net/engineSocket";

export default function ControlsBar({
  onSettings,
  onMemory,
  onHelp,
}: {
  onSettings: () => void;
  onMemory: () => void;
  onHelp: () => void;
}) {
  const uiMode = useEngine((s) => s.uiMode);
  const setUiMode = useEngine((s) => s.setUiMode);
  const persona = useEngine((s) => s.persona);
  const toggles = useEngine((s) => s.toggles);
  const llmMode = String(toggles?.llm ?? "cloud_omni");

  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        gap: 8,
        padding: "8px 16px",
        borderTop: "1px solid var(--panel-border)",
        background: "linear-gradient(0deg, rgba(8,12,22,0.9), rgba(8,12,22,0.4))",
        zIndex: 20,
        flexWrap: "wrap",
      }}
    >
      {/* LLM mode switch */}
      <span className="mlabel" style={{ marginRight: 2 }}>LLM</span>
      {["cloud_omni", "local", "both"].map((m) => (
        <button
          key={m}
          className={`holo-btn ${llmMode === m ? "active" : ""}`}
          onClick={() => postToggle("providers.llm", m)}
        >
          {m === "cloud_omni" ? "OMNI" : m.toUpperCase()}
        </button>
      ))}

      <span style={{ width: 12 }} />

      {/* stop TTS */}
      <button className="holo-btn" style={{ color: "var(--alert)" }} onClick={() => sendWsCommand({ type: "stop_tts" })}>
        ■ STOP
      </button>

      {/* force persona */}
      <span className="mlabel" style={{ marginRight: 2 }}>PERSONA</span>
      {(["moonlight", "zero_two"] as const).map((p) => (
        <button
          key={p}
          className={`holo-btn ${persona === p ? "active" : ""}`}
          onClick={() => sendWsCommand({ type: "force_persona", persona: p })}
        >
          {p === "moonlight" ? "☾ MOON" : "♡ ZT"}
        </button>
      ))}

      {/* mic test — synthetic turn */}
      <button
        className="holo-btn"
        onClick={() => sendWsCommand({ type: "synthetic_wake", persona, text: "mic test" })}
      >
        ◉ MIC TEST
      </button>

      <span style={{ width: 12 }} />

      {/* UI mode */}
      <span className="mlabel" style={{ marginRight: 2 }}>UI</span>
      {(["HOLO", "ASCII", "DEBUG"] as const).map((m) => (
        <button key={m} className={`holo-btn ${uiMode === m ? "active" : ""}`} onClick={() => setUiMode(m)}>
          {m}
        </button>
      ))}
      <span className="mlabel" style={{ fontSize: 8, color: "var(--text-dim)" }}>V/A/D</span>

      <span style={{ width: 12 }} />
      <button className="holo-btn" onClick={onHelp} title="Help (?)">? HELP</button>
      <span style={{ width: 6 }} />
      <button className="holo-btn" onClick={onMemory}>◈ MEMORY</button>
      <button className="holo-btn" onClick={onSettings}>⚙ SETTINGS</button>
    </div>
  );
}
