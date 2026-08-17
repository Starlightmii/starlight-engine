/**
 * MemoryPanel — HOLO-DECK H3: slide-in from the left.
 * Shows the last 10 Starlight Memories entries (/memory/recent) on open,
 * plus read-only vault catalog search (/memory/search).
 */
import { useEffect, useState } from "react";
import { memorySearch, jget } from "../net/engineSocket";
import { ENGINE } from "../net/engineSocket";

interface RecentEntry { ts: string; title: string; desc: string }

export default function MemoryPanel({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [q, setQ] = useState("");
  const [result, setResult] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [recent, setRecent] = useState<RecentEntry[]>([]);

  // load last-10 entries whenever the panel opens
  useEffect(() => {
    if (!open) return;
    (async () => {
      const d = (await jget(`${ENGINE}/memory/recent`, 4000)) as { entries?: RecentEntry[] } | null;
      if (d?.entries) setRecent(d.entries);
    })();
  }, [open]);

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
        <span className="mlabel" style={{ fontSize: 11 }}>STARLIGHT MEMORIES</span>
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

      {result !== null ? (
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
            color: "var(--text)",
          }}
        >
          {result || "no results"}
        </pre>
      ) : (
        <div style={{ flex: 1, marginTop: 12, overflow: "auto" }}>
          <div className="mlabel" style={{ fontSize: 9, marginBottom: 8, color: "var(--text-faint)" }}>
            LAST 10 ENTRIES
          </div>
          {recent.length === 0 && (
            <div className="data" style={{ fontSize: 10, color: "var(--text-dim)" }}>loading…</div>
          )}
          {recent.map((e, i) => (
            <div key={i} style={{ marginBottom: 10, paddingBottom: 8, borderBottom: "1px solid rgba(255,255,255,0.05)" }}>
              <div style={{ display: "flex", gap: 8, alignItems: "baseline" }}>
                <span className="data" style={{ fontSize: 9, color: "var(--primary)", whiteSpace: "nowrap" }}>{e.ts}</span>
                <span style={{ fontSize: 11, color: "var(--text)", fontWeight: 600 }}>{e.title}</span>
              </div>
              {e.desc && <div style={{ fontSize: 10, color: "var(--text-dim)", marginTop: 2, lineHeight: 1.5 }}>{e.desc}</div>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
