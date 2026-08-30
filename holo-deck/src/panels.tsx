/**
 * HUD PANELS — Vitals, Wake meter, Transcript, Event ticker, Latency,
 * Persona nameplate. All read from the store; no engine calls here.
 */
import { useHolo, type Persona } from "./store";

const fmtMs = (v: number | null) => (v === null ? "—" : v >= 1000 ? `${(v / 1000).toFixed(2)}s` : `${Math.round(v)}ms`);
const hexA = (hex: string, a: number) => {
  const r = parseInt(hex.slice(1, 3), 16), g = parseInt(hex.slice(3, 5), 16), b = parseInt(hex.slice(5, 7), 16);
  return `rgba(${r},${g},${b},${a})`;
};

export function PersonaNameplate() {
  const persona = useHolo((s) => s.persona);
  const color = useHolo((s) => s.personaColor);
  const online = useHolo((s) => s.online);
  const sseOpen = useHolo((s) => s.sseOpen);
  const speaking = useHolo((s) => s.speaking);
  const listening = useHolo((s) => s.listening);
  const state = !online ? "OFFLINE" : speaking ? "SPEAKING" : listening ? "LISTENING" : "IDLE";
  return (
    <div className="panel" style={{ textAlign: "center", minWidth: 190 }}>
      <div className="head-font" style={{ fontSize: 20, letterSpacing: "0.18em", color, transition: "color 0.8s ease" }}>
        {persona === "zero_two" ? "ZERO TWO" : "MOONLIGHT"}
      </div>
      <div className="mono" style={{ fontSize: 10, color: "var(--text-dim)", letterSpacing: "0.2em" }}>
        {state} · SSE {sseOpen ? "●" : "○"}
      </div>
    </div>
  );
}

export function Vitals() {
  const v = useHolo((s) => s.vitals);
  const pct = (used: number | null, total: number | null) =>
    used !== null && total ? Math.min(100, (used / total) * 100) : null;
  const vramPct = pct(v.vramUsedMb, v.vramTotalMb);
  return (
    <div className="panel">
      <div className="panel-title">Vitals</div>
      <Bar label="GPU" value={v.gpuUtil} max={100} suffix="%" color="var(--ok)" />
      <Bar label="TEMP" value={v.gpuTemp} max={95} suffix="°C" color="var(--warn)" warn={v.gpuTemp !== null && v.gpuTemp > 80} />
      <Bar label="VRAM" value={vramPct !== null ? vramPct : null} max={100} suffix="%" color="var(--moonlight)"
        valueText={v.vramUsedMb !== null ? `${(v.vramUsedMb / 1024).toFixed(1)}G` : null} />
    </div>
  );
}

function Bar({ label, value, max, suffix, color, warn, valueText }: {
  label: string; value: number | null; max: number; suffix: string; color: string;
  warn?: boolean; valueText?: string | null;
}) {
  const w = value === null ? 0 : Math.min(100, (value / max) * 100);
  return (
    <div className="bar-row">
      <span className="bar-label mono">{label}</span>
      <span className="bar-track">
        <span className="bar-fill" style={{ width: `${w}%`, background: warn ? "var(--alert)" : color }} />
      </span>
      <span className="bar-value mono">
        {valueText ?? (value === null ? "—" : `${Math.round(value)}${suffix}`)}
      </span>
    </div>
  );
}

export function WakeMeter() {
  const w = useHolo((s) => s.wake);
  return (
    <div className="panel">
      <div className="panel-title">Mic</div>
      <Bar label="RMS" value={w.rms} max={0.6} suffix="" color="var(--zero-two)"
        valueText={w.rms === null ? "—" : w.rms.toFixed(3)} />
      <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)", marginTop: 3 }}>
        gain {w.captureGain === null ? "—" : w.captureGain.toFixed(1)}
      </div>
    </div>
  );
}

export function Transcript() {
  const partial = useHolo((s) => s.partial);
  const transcript = useHolo((s) => s.transcript);
  const response = useHolo((s) => s.response);
  const lastResponse = useHolo((s) => s.lastResponse);
  const personaColor = useHolo((s) => s.personaColor);
  const shown = response || lastResponse;
  return (
    <div className="panel transcript">
      <div className="panel-title">Transcript</div>
      {partial ? (
        <div className="you">▸ {partial}</div>
      ) : transcript ? (
        <div className="you">▸ {transcript}</div>
      ) : (
        <div className="you" style={{ opacity: 0.5 }}>▸ …</div>
      )}
      {shown && (
        <div className="her" style={{ color: personaColor }}>
          ◆ {shown}
        </div>
      )}
    </div>
  );
}

export function EventTicker() {
  const events = useHolo((s) => s.events);
  return (
    <div className="panel">
      <div className="panel-title">Events</div>
      <div className="ticker mono">
        {events.slice(0, 8).map((e) => (
          <div key={e.id} className="ticker-row">
            <span style={{ opacity: 0.5 }}>
              {new Date(e.ts * 1000).toLocaleTimeString("en-GB", { hour12: false })}
            </span>
            <span className="ev-name">{e.name}</span>
            <span className="ev-data">{summarize(e)}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function summarize(e: { name: string; data: Record<string, unknown> }): string {
  const d = e.data ?? {};
  for (const k of ["text", "partial", "transcript", "token", "persona", "voice", "level", "latency"]) {
    if (typeof d[k] === "string" || typeof d[k] === "number") return String(d[k]).slice(0, 40);
  }
  return "";
}

export function Latency() {
  const lat = useHolo((s) => s.latency);
  const turns = useHolo((s) => s.turns);
  return (
    <div className="panel">
      <div className="panel-title">Latency</div>
      <div className="mono" style={{ fontSize: 11, color: lat.last !== null && lat.last < 2500 ? "var(--ok)" : "var(--warn)" }}>
        LAST {fmtMs(lat.last)}
      </div>
      <div className="mono" style={{ fontSize: 11, color: "var(--text-dim)" }}>
        P95 {fmtMs(lat.p95)} · TURNS {turns.length}
      </div>
    </div>
  );
}

export function PersonaSwatch({ p }: { p: Persona }) {
  const color = p === "zero_two" ? "var(--zero-two)" : "var(--moonlight)";
  return <span style={{ color, fontSize: 10 }}>◆</span>;
}
