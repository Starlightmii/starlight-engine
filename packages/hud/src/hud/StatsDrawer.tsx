/**
 * StatsDrawer — session intelligence.
 * The UI doesn't just display the session, it UNDERSTANDS it. Everything here
 * is derived client-side from data already in the store (turns, phaseHist,
 * emotionHist) — zero new endpoints, zero engine changes.
 *
 * Shows: total turns, avg / p95 latency, talk-vs-listen balance, dominant
 * emotion, and session uptime.
 */
import type { CSSProperties } from "react";
import { useHolo, type Turn, type Phase } from "../store/holo";

const EMOTION_AXES = ["energy", "warmth", "humor", "confidence", "curiosity", "seriousness"] as const;

function fmtMs(ms: number): string {
  if (ms >= 1000) return (ms / 1000).toFixed(2) + "s";
  return Math.round(ms) + "ms";
}

function latencyOf(t: Turn): number | null {
  // turn.latency is already in MILLISECONDS (matches FlightRecorder thresholds)
  if (typeof t.latency === "number" && t.latency > 0) return t.latency;
  const sum = Object.values(t.stageMs || {}).reduce((a, b) => a + (typeof b === "number" ? b : 0), 0);
  return sum > 0 ? sum : null;
}

export default function StatsDrawer({ onClose }: { onClose: () => void }) {
  const turns = useHolo((s) => s.turns);
  const phaseHist = useHolo((s) => s.phaseHist);
  const emotionHist = useHolo((s) => s.emotionHist);
  const sessionStart = useHolo((s) => s.sessionStart);
  const persona = useHolo((s) => s.persona);
  const pcolor = persona === "zero_two" ? "var(--zero-two)" : "var(--moonlight)";

  // ── latency stats ──
  const lat = turns.map(latencyOf).filter((x): x is number => x !== null).sort((a, b) => a - b);
  const avg = lat.length ? lat.reduce((a, b) => a + b, 0) / lat.length : null;
  const p95 = lat.length ? lat[Math.min(lat.length - 1, Math.floor(lat.length * 0.95))] : null;
  const fastest = lat.length ? lat[0] : null;

  // ── talk / listen balance from phase durations ──
  const now = Date.now() / 1000;
  const dur: Record<Phase, number> = { IDLE: 0, LISTENING: 0, THINKING: 0, SPEAKING: 0 };
  for (let i = 0; i < phaseHist.length; i++) {
    const start = phaseHist[i].ts;
    const end = i + 1 < phaseHist.length ? phaseHist[i + 1].ts : now;
    const d = Math.max(0, end - start);
    dur[phaseHist[i].phase] += d;
  }
  const talk = dur.SPEAKING;
  const listen = dur.LISTENING;
  const active = talk + listen;
  const talkPct = active > 0 ? Math.round((talk / active) * 100) : null;

  // ── dominant emotion (mean across the trajectory) ──
  let domAxis: string | null = null;
  let domVal = 0;
  if (emotionHist.length) {
    for (const ax of EMOTION_AXES) {
      const mean = emotionHist.reduce((a, e) => a + (e[ax] ?? 0), 0) / emotionHist.length;
      if (mean > domVal) { domVal = mean; domAxis = ax; }
    }
  }

  // ── session uptime ──
  const upS = Math.max(0, Math.floor(now - sessionStart));
  const upStr = upS >= 3600 ? `${Math.floor(upS / 3600)}h ${Math.floor((upS % 3600) / 60)}m`
    : upS >= 60 ? `${Math.floor(upS / 60)}m ${upS % 60}s` : `${upS}s`;

  const row: CSSProperties = { display: "flex", justifyContent: "space-between", alignItems: "center", padding: "7px 0", borderBottom: "1px solid var(--glass-border)" };
  const lbl: CSSProperties = { color: "var(--text-dim)", fontSize: 11, letterSpacing: 1 };
  const val: CSSProperties = { fontFamily: "var(--font-mono)", fontSize: 13, color: "var(--text)" };

  return (
    <div
      role="dialog"
      aria-label="session stats"
      aria-modal="true"
      className="shard"
      style={{ position: "absolute", right: 66, top: "50%", transform: "translateY(-50%)", width: 300, maxHeight: "78vh", overflowY: "auto", padding: "16px 18px", zIndex: 40, background: "rgba(13,18,26,0.88)", backdropFilter: "blur(14px) saturate(1.1)" }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
        <div className="head-font" style={{ fontSize: 13, fontWeight: 550, letterSpacing: "-0.01em", color: "var(--text)" }}>◈ SESSION STATS</div>
        <button onClick={onClose} aria-label="close session stats" className="mono" style={{ background: "none", border: "none", color: "var(--text-dim)", cursor: "pointer", fontSize: 14 }}>✕</button>
      </div>

      <div className="micro-label" style={{ margin: "0 0 4px" }}>CONVERSATION</div>
      <div style={row}><span style={lbl}>TOTAL TURNS</span><span style={val}>{turns.length}</span></div>
      <div style={row}><span style={lbl}>AVG LATENCY</span><span style={{ ...val, color: avg !== null && avg < 2000 ? "var(--ok)" : "var(--warn)" }}>{avg !== null ? fmtMs(avg) : "—"}</span></div>
      <div style={row}><span style={lbl}>P95 LATENCY</span><span style={val}>{p95 !== null ? fmtMs(p95) : "—"}</span></div>
      <div style={row}><span style={lbl}>FASTEST TURN</span><span style={{ ...val, color: "var(--ok)" }}>{fastest !== null ? fmtMs(fastest) : "—"}</span></div>

      <div className="micro-label" style={{ margin: "14px 0 4px" }}>BALANCE</div>
      <div style={row}>
        <span style={lbl}>SHE TALKS</span>
        <span style={val}>{talkPct !== null ? talkPct + "%" : "—"}</span>
      </div>
      <div style={row}>
        <span style={lbl}>YOU TALK</span>
        <span style={val}>{talkPct !== null ? (100 - talkPct) + "%" : "—"}</span>
      </div>
      {/* balance bar */}
      <div style={{ height: 6, background: "var(--surface-3)", borderRadius: 3, overflow: "hidden", margin: "6px 0 2px", display: "flex" }}>
        <div style={{ width: (talkPct ?? 50) + "%", background: pcolor, transition: "width 0.4s" }} />
        <div style={{ flex: 1, background: "var(--cyan)", opacity: 0.5 }} />
      </div>

      <div className="micro-label" style={{ margin: "14px 0 4px" }}>EMOTION</div>
      <div style={row}>
        <span style={lbl}>DOMINANT</span>
        <span style={{ ...val, color: pcolor, textTransform: "uppercase" }}>{domAxis ?? "—"}</span>
      </div>
      {domAxis && (
        <div style={{ ...val, fontSize: 11, color: "var(--text-dim)", textAlign: "right" }}>{Math.round(domVal * 100)}% mean</div>
      )}

      <div className="micro-label" style={{ margin: "14px 0 4px" }}>SESSION</div>
      <div style={row}><span style={lbl}>UPTIME</span><span style={val}>{upStr}</span></div>

      <div style={{ marginTop: 12, fontSize: 10, color: "var(--text-dim)", lineHeight: 1.5 }}>
        Derived locally from turns, phase history, and emotion trajectory. No engine calls.
      </div>
    </div>
  );
}
