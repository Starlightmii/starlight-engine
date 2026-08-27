/**
 * ConversationPanel — full turn history (LiveKit Agents UI pattern:
 * "chat and transcript views for message history").
 * Data: VoiceLoopComplete events → store.turns (transcript + response +
 * latency + stage_ms breakdown). Pre-existing engine data, zero changes.
 */
import { useHolo } from "../store/holo";

const fmtTime = (ts: number) =>
  new Date(ts * 1000).toLocaleTimeString("en-GB", { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });

function StageChips({ stageMs, latency }: { stageMs: Record<string, number>; latency: number | null }) {
  const chips: Array<[string, number]> = Object.entries(stageMs)
    .filter(([, v]) => typeof v === "number" && v > 0)
    .map(([k, v]) => [k.replace(/_ms$/, "").replace(/_/g, " "), v]);
  if (chips.length === 0 && latency === null) return null;
  return (
    <div style={{ display: "flex", gap: 6, marginTop: 4, flexWrap: "wrap" }}>
      {chips.map(([k, v]) => (
        <span key={k} className="mono" style={{ fontSize: 8, color: "var(--text-dim)", border: "1px solid var(--glass-border)", padding: "1px 5px" }}>
          {k} {v >= 1000 ? `${(v / 1000).toFixed(2)}s` : `${Math.round(v)}ms`}
        </span>
      ))}
      {latency !== null && (
        <span className="mono" style={{ fontSize: 8, color: latency > 3 ? "var(--warn)" : "var(--ok)", border: `1px solid ${latency > 3 ? "var(--warn)" : "var(--ok)"}`, padding: "1px 5px" }}>
          total {latency.toFixed(2)}s
        </span>
      )}
    </div>
  );
}

export default function ConversationPanel({ onClose }: { onClose: () => void }) {
  const turns = useHolo((s) => s.turns);
  const persona = useHolo((s) => s.persona);
  const pcolor = persona === "zero_two" ? "var(--zero-two)" : "var(--moonlight)";
  const pushToast = useHolo((s) => s.pushToast);

  // export the conversation as a markdown file (client-side, no engine calls)
  const exportMd = () => {
    if (turns.length === 0) { pushToast("nothing to export yet", "warn"); return; }
    const name = persona === "zero_two" ? "Zero Two" : "Moonlight";
    const lines: string[] = [
      `# Conversation with ${name}`,
      ``,
      `_Exported from HOLO-DECK · ${new Date().toLocaleString()}_`,
      ``,
    ];
    // turns are newest-first in the store — reverse for chronological order
    [...turns].reverse().forEach((t) => {
      lines.push(`## ${fmtTime(t.ts)} · ${t.textInput ? "text" : "voice"}`);
      lines.push(``);
      lines.push(`**YOU:** ${t.transcript || "…"}`);
      lines.push(``);
      lines.push(`**${name.toUpperCase()}:** ${t.response || "…"}`);
      const stages = Object.entries(t.stageMs).filter(([, v]) => typeof v === "number" && v > 0);
      if (stages.length || t.latency !== null) {
        const parts = stages.map(([k, v]) => `${k.replace(/_ms$/, "")}: ${Math.round(v as number)}ms`);
        if (t.latency !== null) parts.push(`total: ${t.latency.toFixed(2)}s`);
        lines.push(``);
        lines.push(`> ${parts.join(" · ")}`);
      }
      lines.push(``);
    });
    const blob = new Blob([lines.join("\n")], { type: "text/markdown" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `holo-conversation-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-")}.md`;
    a.click();
    URL.revokeObjectURL(url);
    pushToast(`exported ${turns.length} turns`, "ok");
  };

  return (
    <div
      className="shard"
      role="dialog"
      aria-label="conversation history"
      aria-modal="true"
      style={{
        position: "absolute", top: 60, left: 14, bottom: 90, width: 400,
        zIndex: 40, overflowY: "auto", padding: "14px 16px",
        animation: "riseIn 0.18s ease-out",
        background: "rgba(13,18,26,0.88)", backdropFilter: "blur(14px) saturate(1.1)",
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
        <span className="head-font" style={{ fontSize: 13, fontWeight: 550, letterSpacing: "-0.01em", color: "var(--text)" }}>
          CONVERSATION · {turns.length} TURNS
        </span>
        <div style={{ display: "flex", gap: 6 }}>
          <button onClick={exportMd} className="mono" title="download as markdown" style={{ fontSize: 10, padding: "2px 10px", background: "var(--surface-2)", border: "1px solid var(--border-standard)", borderRadius: 6, color: "var(--text-dim)", cursor: "pointer" }}>⬇ EXPORT</button>
          <button onClick={onClose} aria-label="close conversation" className="mono" style={{ fontSize: 10, padding: "2px 10px", background: "var(--surface-2)", border: "1px solid var(--border-standard)", borderRadius: 6, color: "var(--text-dim)", cursor: "pointer" }}>✕</button>
        </div>
      </div>

      {turns.length === 0 && (
        <div className="mono" style={{ fontSize: 11, color: "var(--text-dim)", lineHeight: 1.7 }}>
          Nothing yet.<br />
          Talk to her — each finished exchange lands here with its latency breakdown.
        </div>
      )}

      {turns.map((t, i) => (
        <div key={i} className="hairline" style={{ marginBottom: 14, paddingBottom: 12 }}>
          <div className="mono" style={{ fontSize: 8, color: "var(--text-dim)", marginBottom: 4 }}>
            {fmtTime(t.ts)}{t.textInput ? " · TEXT" : " · VOICE"}
          </div>
          {/* user */}
          <div style={{ display: "flex", gap: 8, marginBottom: 6 }}>
            <span className="mono" style={{ fontSize: 9, color: "var(--cyan)", minWidth: 32 }}>YOU</span>
            <span className="mono" style={{ fontSize: 11, color: "var(--text)" }}>{t.transcript || "…"}</span>
          </div>
          {/* agent */}
          <div style={{ display: "flex", gap: 8 }}>
            <span className="mono" style={{ fontSize: 9, color: pcolor, minWidth: 32 }}>HER</span>
            <div>
              <span className="mono" style={{ fontSize: 11, color: "var(--text)", opacity: 0.9, lineHeight: 1.5 }}>{t.response || "…"}</span>
              <StageChips stageMs={t.stageMs} latency={t.latency} />
            </div>
          </div>
        </div>
      ))}
    </div>
  );
}
