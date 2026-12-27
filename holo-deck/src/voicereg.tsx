
// ─── P9b: VOICE REGISTRY (R) — read-only RVC/model browser ──────────────────
import { useState } from "react";
import { useHolo } from "./store";

export function VoiceRegistryPanel() {
  const open = useHolo((s) => s.voicePanelOpen);
  const registry = useHolo((s) => s.voiceRegistry);
  const [tab, setTab] = useState<"personas" | "workers">("personas");
  const [sel, setSel] = useState<string | null>(null);

  if (!open) return null;
  const personas = registry?.personas ?? [];
  const workers = registry?.workers ?? [];
  const rows = tab === "personas" ? personas : workers;

  return (
    <div style={{
      // P14-UX: bottom-left, clear of the right-column perf stack (R over
      // Performance/Latency panels overlapped 210x76 — measured). 262px wide
      // fits beside the transcript panel (starts x=210) without covering it.
      position: "fixed", left: 16, bottom: 120, width: 262, maxHeight: "60vh",
      display: "flex", flexDirection: "column", pointerEvents: "auto", zIndex: 30,
    }} className="panel">
      <div className="panel-title" style={{ display: "flex", justifyContent: "space-between" }}>
        <span>Voice Registry</span>
        <span style={{ color: "var(--text-dim)", fontSize: 8 }}>R · READ-ONLY</span>
      </div>

      {/* tab switch (only show workers tab when workers exist) */}
      {workers.length > 0 && (
        <div style={{ display: "flex", gap: 4, marginBottom: 8 }}>
          {(["personas", "workers"] as const).map((t) => (
            <button key={t} onClick={() => { setTab(t); setSel(null); }}
              style={{
                flex: 1, fontSize: 8, letterSpacing: "0.18em", padding: "3px 0", cursor: "pointer",
                borderRadius: 6, border: "1px solid var(--border)", textTransform: "uppercase",
                color: tab === t ? "var(--text)" : "var(--text-dim)",
                background: tab === t ? "var(--card)" : "transparent",
              }}>{t}{t === "personas" ? ` ${personas.length}` : ` ${workers.length}`}</button>
          ))}
        </div>
      )}

      {!registry && (
        <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)", padding: "8px 0" }}>
          fetching starlight-ggml :9880/voices …
        </div>
      )}

      {/* rows */}
      <div style={{ overflowY: "auto", flex: 1 }}>
        {(tab === "personas" || workers.length === 0) && personas.map((p) => (
          <div key={p.id} onClick={() => setSel(sel === p.id ? null : p.id)}
            className="mono" style={{
              fontSize: 9, margin: "4px 0", padding: "5px 7px", borderRadius: 6,
              cursor: "pointer", transition: "background 0.15s ease, border-color 0.15s ease",
              background: sel === p.id ? "var(--card)" : "transparent",
              border: sel === p.id ? "1px solid var(--border)" : "1px solid transparent",
            }}>
            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <span style={{ width: 7, height: 7, borderRadius: "50%",
                background: p.loaded ? "var(--ok)" : "var(--text-dim)",
                boxShadow: p.loaded ? "0 0 6px var(--ok)" : "none" }} />
              <span style={{ color: "var(--text)", fontWeight: 500 }}>{p.display}</span>
              <span style={{ color: p.engine === "ggml_cuda" ? "var(--ok)" : "var(--text-dim)", marginLeft: "auto", fontSize: 8, letterSpacing: "0.08em" }}>
                {p.engine === "ggml_cuda" ? "GGML CUDA" : p.engine === "gpt_sovits" ? "GPT-SoVITS" : "POCKET"}
              </span>
            </div>
            {sel === p.id && (
              <div style={{ marginTop: 5, color: "var(--text-dim)", fontSize: 8, lineHeight: 1.7 }}>
                <div>engine · {p.weights}</div>
                {p.style && <div>emotions · {p.style}</div>}
                <div>state · {p.loaded ? "VRAM-RESIDENT" : "unloaded"}</div>
              </div>
            )}
          </div>
        ))}
        {tab === "workers" && workers.map((w) => (
          <div key={w.id} onClick={() => setSel(sel === w.id ? null : w.id)}
            className="mono" style={{
              fontSize: 9, margin: "4px 0", padding: "4px 6px", borderRadius: 6,
              cursor: "pointer",
              background: sel === w.id ? "var(--card)" : "transparent",
              border: sel === w.id ? "1px solid var(--border)" : "1px solid transparent",
            }}>
            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <span style={{ color: "var(--text)" }}>{w.id}</span>
              <span style={{ color: "var(--text-dim)", marginLeft: "auto", fontSize: 8 }}>
                {w.pocketVoice !== w.id ? w.pocketVoice : ""}
              </span>
            </div>
            {sel === w.id && (
              <div style={{ marginTop: 5, color: "var(--text-dim)", fontSize: 8, lineHeight: 1.7 }}>
                <div>via · pocket:{w.pocketVoice}</div>
                <div>boss · {w.supervisor}</div>
                {w.role && <div>role · {w.role.length > 44 ? w.role.slice(0, 44) + "…" : w.role}</div>}
              </div>
            )}
          </div>
        ))}
      </div>

      <div className="mono" style={{ fontSize: 8, color: "var(--text-dim)", marginTop: 6, letterSpacing: "0.14em" }}>
        {registry ? `${rows.length} SHOWN · ${personas.length + workers.length} TOTAL · NO WRITES` : "MOONLIGHT :9880"}
      </div>
    </div>
  );
}
