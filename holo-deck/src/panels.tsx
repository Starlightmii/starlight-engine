/**
 * HUD PANELS (P7d vision layout) — TOP bar / LEFT voice / RIGHT performance /
 * BOTTOM transcript·activity. Raw event stream = debug overlay (key E).
 */
import { useEffect, useState } from "react";
import { useHolo, STATE_CAPTION, type LifeState, type ActivityLine } from "./store";

const fmtMs = (v: number | null) => (v === null ? "—" : v >= 1000 ? `${(v / 1000).toFixed(1)}s` : `${Math.round(v)}ms`);
const hexA = (hex: string, a: number) => {
  const r = parseInt(hex.slice(1, 3), 16), g = parseInt(hex.slice(3, 5), 16), b = parseInt(hex.slice(5, 7), 16);
  return `rgba(${r},${g},${b},${a})`;
};

// ─── TOP: persona nameplate + wake phrase + MODE + STATE pill + clock ───────
export function TopBar() {
  const persona = useHolo((s) => s.persona);
  const color = useHolo((s) => s.personaColor);
  const wakePhrase = useHolo((s) => s.wakePhrase);
  const lifeState = useHolo((s) => s.lifeState);
  const view = useHolo((s) => s.view);
  const online = useHolo((s) => s.online);
  const sseOpen = useHolo((s) => s.sseOpen);
  const reconnectIn = useHolo((s) => s.reconnectIn);
  const demoMode = useHolo((s) => s.demoMode);
  const [clock, setClock] = useState("");
  useEffect(() => {
    const t = setInterval(() => setClock(new Date().toLocaleTimeString("en-GB", { hour12: false })), 1000);
    return () => clearInterval(t);
  }, []);

  const stateColor: Record<LifeState, string> = {
    OFFLINE: "var(--text-dim)", BOOTING: "var(--warn)", IDLE: "var(--text)",
    LISTENING: "var(--ok)", THINKING: "var(--warn)", SPEAKING: "var(--moonlight)",
    INTERRUPTED: "var(--alert)", ERROR: "var(--alert)",
  };

  return (
    <div style={{ display: "flex", alignItems: "center", gap: 14, width: "100%", pointerEvents: "auto" }}>
      <div className="panel" style={{ display: "flex", alignItems: "center", gap: 12, minWidth: 0, flex: "0 0 auto" }}>
        <span className="head-font" style={{ fontSize: 18, letterSpacing: "0.16em", color, transition: "color 0.8s" }}>
          {persona === "zero_two" ? "ZERO TWO" : "MOONLIGHT"}
        </span>
        <span className="mono" style={{ fontSize: 9, color: "var(--text-dim)" }}>"{wakePhrase}"</span>
      </div>
      <span className="mono panel" style={{ fontSize: 9, padding: "3px 8px", color: "var(--cyan, #7DD3FC)" }}>
        MODE {view.toUpperCase()}
      </span>
      <span
        className="mono panel"
        role="status"
        aria-label={`state: ${lifeState.toLowerCase()}`}
        style={{
          fontSize: 10, padding: "3px 10px", letterSpacing: "0.14em",
          color: stateColor[lifeState],
          borderColor: lifeState === "ERROR" ? "var(--alert)" : undefined,
        }}
      >
        {lifeState}
        {lifeState === "SPEAKING" && (
          <SpeakSeconds />
        )}
      </span>
      {/* LIVE / DEMO badge (P7e) */}
      <span
        className="mono panel"
        style={{
          fontSize: 9, padding: "3px 8px",
          color: sseOpen ? "var(--ok)" : demoMode ? "var(--warn)" : "var(--alert)",
        }}
        title={sseOpen ? "live engine stream" : demoMode ? "observer demo heartbeat — engine unreachable" : "disconnected"}
      >
        {sseOpen ? "● LIVE" : demoMode ? `◐ DEMO · retry ${reconnectIn}s` : `○ OFFLINE · retry ${reconnectIn}s`}
      </span>
      <div style={{ flex: 1 }} />
      <span className="mono" style={{ fontSize: 12, color: "var(--text-dim)" }}>{clock}</span>
    </div>
  );
}

function SpeakSeconds() {
  const speakStartTs = useHolo((s) => s.speakStartTs);
  const speaking = useHolo((s) => s.speaking);
  const [n, setN] = useState(0);
  useEffect(() => {
    if (!speaking) return;
    setN(Math.max(0, Math.round(Date.now() / 1000 - speakStartTs)));
    const t = setInterval(() => setN(Math.max(0, Math.round(Date.now() / 1000 - speakStartTs))), 500);
    return () => clearInterval(t);
  }, [speaking, speakStartTs]);
  return <span style={{ color: "var(--text-dim)" }}> ~{n}s</span>;
}

// ─── state caption under the sphere (the iconic build's voice) ──────────────
export function StateCaption() {
  const lifeState = useHolo((s) => s.lifeState);
  const color = useHolo((s) => s.personaColor);
  return (
    <div id="state-caption" className="mono" style={{
      position: "absolute", bottom: 118, left: 0, right: 0, textAlign: "center",
      fontSize: 10, letterSpacing: "0.28em", pointerEvents: "none",
      color: lifeState === "OFFLINE" ? "var(--text-dim)" : lifeState === "ERROR" || lifeState === "INTERRUPTED" ? "var(--alert)" : color,
      opacity: 0.9,
    }}>
      {STATE_CAPTION[lifeState]}
      {lifeState === "SPEAKING" && <SpeakSeconds />}
    </div>
  );
}

// ─── LEFT: VOICE panel (P7d) ────────────────────────────────────────────────
export function VoicePanel() {
  const wake = useHolo((s) => s.wake);
  const vad = useHolo((s) => s.vadState);
  const spectrum = useHolo((s) => s.spectrum);
  const persona = useHolo((s) => s.persona);
  const spike = wake.spike > 0 && Date.now() - wake.spike < 400;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10, width: 210, pointerEvents: "auto" }}>
      <div className="panel">
        <div className="panel-title">Voice</div>
        <Bar label="RMS" value={wake.rms} max={0.6} color="var(--zero-two)" flash={spike}
          valueText={wake.rms.toFixed(3)} />
        <div className="mono" style={{ fontSize: 9, color: vad === "speech" ? "var(--ok)" : "var(--text-dim)", marginTop: 2 }}>
          VAD {vad.toUpperCase()}{wake.captureGain !== null ? ` · GAIN ${wake.captureGain.toFixed(1)}` : ""}
        </div>
      </div>

      <div className="panel">
        <div className="panel-title">Wake Score</div>
        {(["moonlight", "zero_two"] as const).map((p) => {
          const score = wake.scores[p];
          const threshold = wake.thresholds[p];
          const over = score !== null && threshold !== null && score >= threshold;
          return (
            <div key={p} className="mono" style={{ display: "flex", alignItems: "center", gap: 6, margin: "3px 0", fontSize: 9 }}>
              <span style={{ width: 58, color: p === persona ? "var(--text)" : "var(--text-dim)" }}>
                {p === "moonlight" ? "MOON" : "ZERO2"}
              </span>
              <span className="bar-track">
                <span className="bar-fill" style={{
                  width: `${Math.min(100, (score ?? 0) * 100)}%`,
                  background: over ? "var(--ok)" : hexA(p === "moonlight" ? "#C4B5FD" : "#F472B6", 0.8),
                }} />
                {/* threshold tick */}
                {threshold !== null && (
                  <span style={{
                    position: "absolute", left: `${Math.min(100, threshold * 100)}%`, top: -2,
                    width: 1, height: 9, background: "var(--text-dim)",
                  }} />
                )}
              </span>
              <span style={{ width: 30, textAlign: "right", color: over ? "var(--ok)" : "var(--text-dim)" }}>
                {score === null ? "—" : score.toFixed(2)}
              </span>
            </div>
          );
        })}
      </div>

      {/* spectrum mini (derived) */}
      <div className="panel">
        <div className="panel-title">Spectrum</div>
        <div style={{ display: "flex", alignItems: "flex-end", gap: 2, height: 34 }}>
          {spectrum.map((v, i) => (
            <span key={i} style={{
              flex: 1, height: `${Math.max(4, v * 100)}%`,
              background: hexA("#C4B5FD", 0.25 + v * 0.6),
              borderRadius: 1,
            }} />
          ))}
        </div>
      </div>

      <EmotionBars />
    </div>
  );
}

// ─── P7b: emotion 6-axis mini bars ──────────────────────────────────────────
function EmotionBars() {
  const e = useHolo((s) => s.emotion);
  const axes: Array<[string, number]> = [
    ["ENR", e.energy], ["WRM", e.warmth], ["HUM", e.humor],
    ["CNF", e.confidence], ["CUR", e.curiosity], ["SRS", e.seriousness],
  ];
  return (
    <div className="panel">
      <div className="panel-title">Emotion</div>
      {axes.map(([k, v]) => (
        <div key={k} className="mono" style={{ display: "flex", alignItems: "center", gap: 6, margin: "2px 0", fontSize: 9 }}>
          <span style={{ width: 26, color: "var(--text-dim)" }}>{k}</span>
          <span className="bar-track" style={{ position: "relative" }}>
            <span className="bar-fill" style={{ width: `${v * 100}%`, background: "var(--moonlight)", opacity: 0.75 }} />
          </span>
        </div>
      ))}
    </div>
  );
}

// ─── RIGHT: PERFORMANCE panel (P7d) ─────────────────────────────────────────
export function PerfPanel() {
  const v = useHolo((s) => s.vitals);
  const gpuHist = useHolo((s) => s.gpuHist);
  const latency = useHolo((s) => s.latency);
  const services = useHolo((s) => s.services);

  const vramPct = v.vramUsedMb !== null && v.vramTotalMb ? (v.vramUsedMb / v.vramTotalMb) * 100 : null;
  // latency targets (spec): ack 300ms / first-audio 4s / turn 8s
  const latColor = (x: number | null, target: number) =>
    x === null ? "var(--text-dim)" : x <= target ? "var(--ok)" : x <= target * 2 ? "var(--warn)" : "var(--alert)";

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10, width: 210, pointerEvents: "auto" }}>
      <div className="panel">
        <div className="panel-title">Performance</div>
        <Bar label="GPU" value={v.gpuUtil} max={100} color="var(--ok)" valueText={v.gpuUtil === null ? "—" : `${Math.round(v.gpuUtil)}%`} />
        <Bar label="TEMP" value={v.gpuTemp} max={95} color="var(--warn)" warn={v.gpuTemp !== null && v.gpuTemp > 80}
          valueText={v.gpuTemp === null ? "—" : `${Math.round(v.gpuTemp)}°C`} />
        <Bar label="VRAM" value={vramPct} max={100} color="var(--moonlight)"
          valueText={v.vramUsedMb === null ? "—" : `${(v.vramUsedMb / 1024).toFixed(1)}G`} />
        {/* trend sparkline */}
        <div style={{ display: "flex", alignItems: "flex-end", gap: 1, height: 26, marginTop: 4 }}>
          {gpuHist.slice(-40).map((g, i) => (
            <span key={i} style={{
              flex: 1, height: `${Math.max(3, g)}%`,
              background: hexA("#34D399", 0.2 + (g / 100) * 0.55), borderRadius: 1,
            }} />
          ))}
          {gpuHist.length === 0 && (
            <span className="mono" style={{ fontSize: 9, color: "var(--text-dim)" }}>no trend yet</span>
          )}
        </div>
      </div>

      <div className="panel">
        <div className="panel-title">Latency</div>
        <div className="mono" style={{ fontSize: 10, color: latColor(latency.last, 8000) }}>
          TURN {fmtMs(latency.last)} <span style={{ opacity: 0.5 }}>/ 8s</span>
        </div>
        <div className="mono" style={{ fontSize: 10, color: "var(--text-dim)" }}>
          AVG {fmtMs(latency.avg)} · P95 {fmtMs(latency.p95)}
        </div>
      </div>

      <div className="panel">
        <div className="panel-title">Services</div>
        {([
          ["ENGINE", "8771", services.engine],
          ["ASR", "8765", services.asr],
          ["TTS-Q", "9880", services.ttsQ],
          ["TTS-F", "9881", services.ttsFast],
          ["ROUTER", "20128", services.router],
        ] as Array<[string, string, boolean]>).map(([name, port, up]) => (
          <div key={name} className="mono" style={{ display: "flex", alignItems: "center", gap: 7, fontSize: 9, margin: "3px 0" }}>
            <span style={{
              width: 7, height: 7, borderRadius: "50%",
              background: up ? "var(--ok)" : "var(--alert)",
              boxShadow: up ? "0 0 6px var(--ok)" : "none",
            }} />
            <span style={{ color: up ? "var(--text)" : "var(--text-dim)" }}>{name}</span>
            <span style={{ color: "var(--text-dim)" }}>:{port}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

// ─── BOTTOM: TRANSCRIPT · ACTIVITY (P7d meaningful lines) ──────────────────
export function BottomPanel() {
  const partial = useHolo((s) => s.partial);
  const transcript = useHolo((s) => s.transcript);
  const activity = useHolo((s) => s.activity);
  const color = useHolo((s) => s.personaColor);

  return (
    <div className="panel" style={{ pointerEvents: "auto", width: "100%", maxWidth: 860, alignSelf: "center" }}>
      <div className="panel-title">Transcript · Activity</div>
      <div style={{ display: "flex", flexDirection: "column", gap: 2, maxHeight: 120, overflow: "hidden" }}>
        {partial ? (
          <Line kind="you" text={partial} live />
        ) : transcript ? (
          <Line kind="you" text={transcript} />
        ) : null}
        {activity.slice(0, 7).map((a) => (
          <Line key={a.id} kind={a.kind} text={a.text} demo={a.demo} color={color} />
        ))}
        {activity.length === 0 && !transcript && (
          <Line kind="system" text={useHolo.getState().online ? "awaiting voice…" : "observer mode — waiting for engine"} />
        )}
      </div>
    </div>
  );
}

function Line({ kind, text, demo, live, color }: { kind: ActivityLine["kind"]; text: string; demo?: boolean; live?: boolean; color?: string }) {
  const prefix: Record<ActivityLine["kind"], string> = {
    you: "> you:", moonlight: "◆ moonlight:", recall: "◆ recall:", memory: "◆ memory:", system: "·",
  };
  const col = kind === "moonlight" ? color ?? "var(--moonlight)"
    : kind === "you" ? "var(--text)"
    : kind === "recall" ? "var(--ok)"
    : kind === "memory" ? "var(--warn)"
    : "var(--text-dim)";
  return (
    <div className="mono" style={{ fontSize: 11, color: col, opacity: demo ? 0.55 : 1 }}>
      {prefix[kind]} {text}{live ? " ▌" : ""}{demo ? "  (demo)" : ""}
    </div>
  );
}

// ─── DEBUG overlay: raw event stream (key E) ────────────────────────────────
export function DebugTicker({ open }: { open: boolean }) {
  const events = useHolo((s) => s.events);
  if (!open) return null;
  return (
    <div className="panel" style={{
      position: "absolute", left: 240, top: 70, maxHeight: 300, overflow: "hidden",
      pointerEvents: "none", opacity: 0.85, zIndex: 30,
    }}>
      <div className="panel-title">Event Stream (debug)</div>
      <div className="ticker mono">
        {events.slice(0, 10).map((e) => (
          <div key={e.id} className="ticker-row">
            <span style={{ opacity: 0.4 }}>{new Date(e.ts * 1000).toLocaleTimeString("en-GB", { hour12: false })}</span>
            <span className="ev-name" style={{ color: e.demo ? "var(--warn)" : "var(--text)" }}>
              {e.name}{e.demo ? " (demo)" : ""}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

// ─── shared bar ─────────────────────────────────────────────────────────────
function Bar({ label, value, max, color, warn, valueText, flash }: {
  label: string; value: number | null; max: number; color: string;
  warn?: boolean; valueText?: string | null; flash?: boolean;
}) {
  const w = value === null ? 0 : Math.min(100, (value / max) * 100);
  return (
    <div className="bar-row">
      <span className="bar-label mono">{label}</span>
      <span className="bar-track" style={{ position: "relative", boxShadow: flash ? "0 0 8px var(--zero-two)" : undefined }}>
        <span className="bar-fill" style={{ width: `${w}%`, background: warn || flash ? "var(--alert)" : color }} />
      </span>
      <span className="bar-value mono">{valueText ?? (value === null ? "—" : `${Math.round(value)}`)}</span>
    </div>
  );
}
