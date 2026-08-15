/**
 * MemoryPanel — /memory/search on demand (§6/P6). Slide-in from the left,
 * read-only vault catalog search via the engine.
 */
import { useState } from "react";
import { memorySearch } from "../net/engineSocket";

export default function MemoryPanel({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [q, setQ] = useState("");
  const [result, setResult] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async () => {
    if (!q.trim() || busy) return;
    setBusy(true);
    setResult(null);
    const r = await memorySearch(q.trim());
    setResult(r);
    setBusy(false);
  };

  return (
    <div
      style={{
        position: "fixed",
        top: 0,
        left: 0,
        bottom: 0,
        width: 380,
        zIndex: 100,
        transform: open ? "translateX(0)" : "translateX(-105%)",
        transition: "transform 220ms ease",
        background: "rgba(8, 12, 22, 0.96)",
        borderRight: "1px solid var(--panel-border)",
        padding: "16px 18px",
        display: "flex",
        flexDirection: "column",
        backdropFilter: "blur(8px)",
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
        <span className="mlabel" style={{ color: "var(--primary)", fontSize: 11 }}>▸ MEMORY VAULT SEARCH</span>
        <button className="holo-btn" onClick={onClose}>✕</button>
      </div>

      <div style={{ display: "flex", gap: 6 }}>
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && run()}
          placeholder="query the vault…"
          style={{
            flex: 1,
            background: "rgba(255,255,255,0.04)",
            border: "1px solid var(--panel-border)",
            color: "var(--text)",
            fontFamily: "var(--font-mono)",
            fontSize: 12,
            padding: "7px 10px",
            outline: "none",
          }}
        />
        <button className="holo-btn" onClick={run} style={{ opacity: busy ? 0.4 : 1 }}>
          {busy ? "…" : "SEARCH"}
        </button>
      </div>

      <pre
        className="data"
        style={{
          flex: 1,
          marginTop: 12,
          overflow: "auto",
          fontSize: 10,
          lineHeight: 1.6,
          whiteSpace: "pre-wrap",
          wordBreak: "break-word",
          color: result ? "var(--text)" : "var(--text-dim)",
        }}
      >
        {busy ? "searching starlight memories…" : result ?? "read-only search over ~/Documents/Starlight Memories"}
      </pre>
    </div>
  );
}
