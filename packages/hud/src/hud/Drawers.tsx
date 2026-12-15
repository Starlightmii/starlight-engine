/**
 * DRAWERS — slide-in glass panels (right edge).
 * All consume PRE-EXISTING engine endpoints:
 *  - GET/POST /loop/config and /loop/providers/* (live engine settings)
 *  - GET /engine/memory/recent + /engine/memory/search?q=
 *  - WS synthetic_wake / stop_tts  (pre-existing test paths)
 *  - GET /engine/capabilities, /engine/metrics, /engine/status
 */
import { useEffect, useRef, useState } from "react";
import { useHolo, type PersonaId } from "../store/holo";
import { sendWs } from "../net/ws";
import { SoundFX } from "../sound/SoundFX";
import StatsDrawer from "./StatsDrawer";
import ProviderSettings from "../ProviderSettings";
import PipelineSettings from "../PipelineSettings";
import {feedLabel, savePersona, useConfigFeed, useVoiceStatsFeed} from "../providerFeed";
import {object} from "../settingsTransport";

export type DrawerId = "settings" | "persona" | "memories" | "tests" | "stats" | null;

// ─── shared drawer shell ────────────────────────────────────────────────────
function Drawer({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  // P112: focus the close button when the drawer opens — keyboard users land
  // inside the drawer instead of on <body>, and Tab proceeds from here.
  const panelRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const first = panelRef.current?.querySelector<HTMLElement>("button");
    first?.focus();
  }, []);
  // P113: keep Tab inside the dialog while it's open — at the last control,
  // wrap to the first; Shift+Tab from the first wraps to the last.
  const trapTab = (e: React.KeyboardEvent) => {
    if (e.key !== "Tab" || !panelRef.current) return;
    const focusables = Array.from(panelRef.current.querySelectorAll<HTMLElement>(
      'button, input, select, textarea, summary, [role="button"], [href], [tabindex]:not([tabindex="-1"])'
    )).filter(element => !element.hasAttribute("disabled") && element.getClientRects().length > 0);
    if (focusables.length === 0) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };
  return (
    <div
      ref={panelRef}
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onKeyDown={trapTab}
      className="shard"
      style={{
        position: "absolute", top: 60, right: 14, bottom: 90, width: 360,
        zIndex: 40, overflowY: "auto", padding: "14px 16px",
        animation: "riseIn 0.18s ease-out",
        background: "rgba(13,18,26,0.88)", backdropFilter: "blur(14px) saturate(1.1)",
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
        <span className="head-font" style={{ fontSize: 13, fontWeight: 550, letterSpacing: "-0.01em", color: "var(--text)" }}>{title}</span>
        <button onClick={onClose} aria-label="close drawer" className="mono" style={{ ...btn, padding: "2px 10px" }}>✕</button>
      </div>
      {children}
    </div>
  );
}

const btn: React.CSSProperties = {
  fontSize: 10, padding: "5px 10px", background: "var(--surface-2)",
  border: "1px solid var(--border-standard)", borderRadius: 6, color: "var(--text-dim)", cursor: "pointer",
  letterSpacing: "0.02em",
};

const row: React.CSSProperties = {
  display: "flex", justifyContent: "space-between", alignItems: "center",
  padding: "7px 0", borderBottom: "1px solid var(--border-subtle)",
};

// ─── SETTINGS: toggles + LLM mode ───────────────────────────────────────────
function SettingsDrawer({ onClose }: { onClose: () => void }) {
  const [soundOn, setSoundOn] = useState(SoundFX.isEnabled());
  const calmMode = useHolo((s) => s.calmMode);
  return (
    <Drawer title="SETTINGS" onClose={onClose}>
      <ProviderSettings />
      <PipelineSettings />

      {/* P104: UI SOUND — actionable control before read-only telemetry */}
      <div className="micro-label" style={{ margin: "14px 0 4px" }}>UI SOUND · FRONTEND</div>
      <div style={row}>
        <span className="mono" style={{ fontSize: 11, color: "var(--text)" }}>interface cues (wake/send/error)</span>
        <button
          onClick={() => { const v = !soundOn; SoundFX.setEnabled(v); setSoundOn(v); }}
          aria-pressed={soundOn}
          className="mono"
          style={{ ...btn, color: soundOn ? "var(--ok)" : "var(--text-dim)", borderColor: soundOn ? "var(--ok)" : undefined }}
        >
          {soundOn ? "ON" : "OFF"}
        </button>
      </div>
      <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)", marginTop: 4 }}>
        synthesized Web Audio · never touches her voice
      </div>

      {/* P103 — CALM MODE: tone down ambient motion, independent of the OS setting */}
      <div className="micro-label" style={{ margin: "14px 0 4px" }}>MOTION</div>
      <div style={row}>
        <span className="mono" style={{ fontSize: 11, color: "var(--text)" }}>calm mode (less spin/twinkle/wave)</span>
        <button
          onClick={() => useHolo.setState({ calmMode: !useHolo.getState().calmMode })}
          aria-pressed={calmMode}
          className="mono"
          style={{ ...btn, color: calmMode ? "var(--ok)" : "var(--text-dim)", borderColor: calmMode ? "var(--ok)" : undefined }}
        >
          {calmMode ? "ON" : "OFF"}
        </button>
      </div>
      <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)", marginTop: 4 }}>
        default follows your system's reduced-motion setting · persisted
      </div>

    </Drawer>
  );
}

// ─── PERSONA: acknowledged voice-engine preference ─────────────────────────
const PERSONA_OPTIONS: Array<{id: PersonaId; name: string; color: string}> = [
  {id: "moonlight", name: "Moonlight", color: "#6EE7A0"},
  {id: "zero_two", name: "Zero Two", color: "#F87171"},
];
function PersonaDrawer({ onClose }: { onClose: () => void }) {
  const feed = useConfigFeed();
  const stats = useVoiceStatsFeed();
  const current = feed.data?.persona;
  const currentName = PERSONA_OPTIONS.find(option => option.id === current)?.name ?? "Not reported";
  const blocked = feed.status !== "live" || feed.mutation.pending;
  const scoped = feed.mutation.scope === "persona";
  const message = scoped ? feed.mutation.message
    : feed.mutation.pending ? "Another voice settings request is in progress…" : "";
  const failed = scoped && feed.mutation.error;
  const wakeWords = object(stats.data?.wake_words);
  const switchTo = async (persona: PersonaId) => {
    const result = await savePersona(persona);
    if (result.ok) useHolo.getState().pushToast(result.message, "ok");
  };

  return (
    <Drawer title="PERSONA" onClose={onClose}>
      <div className="mono" style={{ fontSize: 11, color: "var(--text)", marginBottom: 6 }}>
        Current persona: {currentName}
      </div>
      <div className="mono" style={{ fontSize: 10, color: "var(--text-dim)", marginBottom: 10 }}>
        {feedLabel(feed)}
      </div>
      {PERSONA_OPTIONS.map(option => {
        const active = current === option.id;
        const rawWords = wakeWords[option.id];
        const words = Array.isArray(rawWords) ? rawWords.filter((word): word is string => typeof word === "string") : [];
        return (
          <button
            key={option.id}
            type="button"
            aria-pressed={active}
            disabled={blocked}
            onClick={() => void switchTo(option.id)}
            style={{
              ...row, width: "100%", textAlign: "left",
              cursor: blocked ? "not-allowed" : "pointer", padding: "10px 8px",
              border: active ? "1px solid " + option.color : "1px solid var(--border-standard)",
              borderRadius: active ? 8 : undefined,
              background: active ? "var(--surface-2)" : "transparent",
              opacity: blocked ? 0.65 : 1,
            }}
          >
            <div>
              <div className="head-font" style={{ fontSize: 13, fontWeight: 550, letterSpacing: "-0.01em", color: option.color }}>
                {option.name.toUpperCase()}
              </div>
              <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)", marginTop: 2 }}>
                Wake words{stats.data && stats.status !== "live" ? " (last confirmed)" : ""}: {words.length ? words.join(", ") : "Not reported"}
              </div>
            </div>
            <span className="mono" style={{ fontSize: 10, color: active ? "var(--ok)" : "var(--text-dim)" }}>
              {active ? "● CURRENT" : "SELECT →"}
            </span>
          </button>
        );
      })}
      {message && <div className="mono" role={failed ? "alert" : "status"} style={{ fontSize: 10, color: failed ? "var(--alert)" : "var(--warn)", marginTop: 10 }}>{message}</div>}
      <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)", marginTop: 12, lineHeight: 1.6 }}>
        Changes are saved after the voice engine confirms them. Wake words can change the current persona.
      </div>
    </Drawer>
  );
}

// ─── MEMORIES: recent + search ──────────────────────────────────────────────
function MemoriesDrawer({ onClose }: { onClose: () => void }) {
  const [entries, setEntries] = useState<Array<{ ts: string; title: string; desc: string }>>([]);
  const [q, setQ] = useState("");
  const [searched, setSearched] = useState(false);
  const [loading, setLoading] = useState(false);

  const loadRecent = async () => {
    setLoading(true);
    try {
      const r = await fetch("/engine/memory/recent");
      const d = await r.json();
      setEntries(d.entries ?? []);
      setSearched(false);
    } catch { setEntries([]); }
    setLoading(false);
  };
  useEffect(() => { loadRecent(); }, []);

  const search = async () => {
    if (!q.trim()) return;
    setLoading(true);
    try {
      const r = await fetch(`/engine/memory/search?q=${encodeURIComponent(q.trim())}`);
      const d = await r.json();
      setEntries(d.entries ?? d.results ?? []);
      setSearched(true);
    } catch { setEntries([]); }
    setLoading(false);
  };

  return (
    <Drawer title="MEMORIES" onClose={onClose}>
      <div style={{ display: "flex", gap: 6, marginBottom: 10 }}>
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") search(); e.stopPropagation(); }}
          placeholder="search the vault…"
          spellCheck={false}
          style={{
            flex: 1, background: "var(--surface-2)", border: "1px solid var(--border-standard)", borderRadius: 6,
            color: "var(--text)", fontFamily: "var(--font-mono)", fontSize: 11, padding: "5px 8px", outline: "none",
          }}
        />
        <button onClick={search} className="mono" style={btn}>SEARCH</button>
        <button onClick={loadRecent} className="mono" style={btn}>RECENT</button>
      </div>
      <div className="micro-label" style={{ marginBottom: 6 }}>
        {searched ? `SEARCH RESULTS · "${q}"` : "RECENT VAULT ENTRIES"} {loading && "· LOADING…"}
      </div>
      {entries.map((e, i) => (
        <div key={i} style={{ padding: "8px 0", borderBottom: "1px solid var(--border-subtle)" }}>
          <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)" }}>{e.ts}</div>
          <div className="mono" style={{ fontSize: 11, color: "var(--cyan)", marginTop: 2 }}>{e.title}</div>
          {e.desc && <div className="mono" style={{ fontSize: 10, color: "var(--text)", marginTop: 3, lineHeight: 1.5, opacity: 0.85 }}>{e.desc}</div>}
        </div>
      ))}
      {entries.length === 0 && !loading && (
        <div className="mono" style={{ fontSize: 10, color: "var(--text-dim)", lineHeight: 1.7 }}>
          {searched
            ? <>nothing in the vault matches <span style={{ color: "var(--text)" }}>"{q}"</span> — try another word</>
            : <>the vault is quiet for now — things she notices will gather here</>}
        </div>
      )}
    </Drawer>
  );
}

// ─── TESTS: synthetic wake + stop TTS + metrics/status ──────────────────────
function TestsDrawer({ onClose }: { onClose: () => void }) {
  const wsConnected = useHolo((s) => s.wsConnected);
  const [msg, setMsg] = useState("");
  const [metrics, setMetrics] = useState<Record<string, unknown> | null>(null);
  const [status, setStatus] = useState<Record<string, unknown> | null>(null);

  const load = async () => {
    try {
      const [m, s] = await Promise.all([
        fetch("/engine/metrics").then((r) => r.json()),
        fetch("/engine/status").then((r) => r.json()),
      ]);
      setMetrics(m);
      setStatus(s);
    } catch { setMsg("failed to load metrics/status"); }
  };
  useEffect(() => { load(); }, []);

  const syntheticWake = (persona: PersonaId) => {
    if (!wsConnected) { setMsg("WS not connected"); return; }
    sendWs({ type: "synthetic_wake", persona, text: "system test" });
    setMsg(`synthetic_wake → ${persona} fired`);
  };

  const stopTts = () => {
    if (!wsConnected) { setMsg("WS not connected"); return; }
    sendWs({ type: "stop_tts" });
    setMsg("stop_tts sent (barge-in path)");
  };

  const counters = (metrics?.event_counters ?? {}) as Record<string, number>;
  const services = (status?.services ?? {}) as Record<string, { status: string; critical?: boolean }>;

  return (
    <Drawer title="TESTS + DIAGNOSTICS" onClose={onClose}>
      <div className="micro-label" style={{ marginBottom: 6 }}>SYNTHETIC WAKE · PRE-EXISTING WS PATH</div>
      <div style={{ display: "flex", gap: 6, marginBottom: 4 }}>
        <button onClick={() => syntheticWake("moonlight")} className="mono" style={{ ...btn, flex: 1 }}>WAKE MOONLIGHT</button>
        <button onClick={() => syntheticWake("zero_two")} className="mono" style={{ ...btn, flex: 1 }}>WAKE ZERO TWO</button>
      </div>
      <button onClick={stopTts} className="mono" style={{ ...btn, width: "100%", marginTop: 6, color: "var(--alert)", borderColor: "var(--alert)" }}>
        ■ STOP TTS (barge-in)
      </button>

      <div className="micro-label" style={{ margin: "14px 0 4px" }}>SERVICE STATUS · /status</div>
      {Object.entries(services).map(([k, v]) => (
        <div key={k} style={row}>
          <span className="mono" style={{ fontSize: 10, color: "var(--text-dim)" }}>{k}{v.critical ? " *" : ""}</span>
          <span className="mono" style={{ fontSize: 10, color: v.status === "ok" ? "var(--ok)" : "var(--alert)" }}>{v.status}</span>
        </div>
      ))}

      <div className="micro-label" style={{ margin: "14px 0 4px" }}>EVENT COUNTERS · /metrics</div>
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "2px 12px" }}>
        {Object.entries(counters).slice(0, 16).map(([k, v]) => (
          <div key={k} className="mono" style={{ fontSize: 9, color: "var(--text-dim)", display: "flex", justifyContent: "space-between" }}>
            <span>{k}</span><span style={{ color: "var(--text)" }}>{v}</span>
          </div>
        ))}
      </div>

      {msg && <div className="mono" style={{ fontSize: 10, color: "var(--warn)", marginTop: 10 }}>▸ {msg}</div>}
    </Drawer>
  );
}

// ─── launcher rail (right edge buttons) ─────────────────────────────────────
export function DrawerRail({ active, onSelect }: { active: DrawerId; onSelect: (d: DrawerId) => void }) {
  const items: Array<[Exclude<DrawerId, null>, string, string]> = [
    ["persona", "◐", "PERSONA"],
    ["memories", "❖", "MEMORIES"],
    ["settings", "⚙", "SETTINGS"],
    ["tests", "⚡", "TESTS"],
    ["stats", "◈", "SESSION STATS"],
  ];
  return (
    <div style={{ position: "absolute", right: 14, top: "50%", transform: "translateY(-50%)", zIndex: 30, display: "flex", flexDirection: "column", gap: 8 }}>
      {items.map(([id, icon, label]) => (
        <button
          key={id}
          onClick={() => onSelect(active === id ? null : id)}
          title={label}
          aria-label={`${label.toLowerCase()} drawer`}
          aria-pressed={active === id}
          className="mono"
          style={{
            width: 40, height: 40, fontSize: 16, display: "flex", alignItems: "center", justifyContent: "center",
            background: active === id ? "var(--surface-2)" : "transparent",
            border: `1px solid ${active === id ? "var(--cyan)" : "var(--glass-border)"}`,
            color: active === id ? "var(--cyan)" : "var(--text-dim)", cursor: "pointer",
            boxShadow: active === id ? "0 2px 10px rgba(0,0,0,0.35)" : undefined,
          }}
        >
          {icon}
        </button>
      ))}
    </div>
  );
}

export function Drawers({ active, onClose }: { active: DrawerId; onClose: () => void }) {
  if (active === "settings") return <SettingsDrawer onClose={onClose} />;
  if (active === "persona") return <PersonaDrawer onClose={onClose} />;
  if (active === "memories") return <MemoriesDrawer onClose={onClose} />;
  if (active === "tests") return <TestsDrawer onClose={onClose} />;
  if (active === "stats") return <StatsDrawer onClose={onClose} />;
  return null;
}
