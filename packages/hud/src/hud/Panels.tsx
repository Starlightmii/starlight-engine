/**
 * HUD PANELS (§4) — corner-bracket glass shards, uppercase micro-labels.
 * All read-only; the only writes are the two pre-existing experimental
 * endpoints, gated behind the EXPERIMENTAL toggle (off by default).
 */
import { useEffect, useState, type CSSProperties } from "react";
import { useHolo, type PersonaId, type ServiceState } from "../store/holo";
import Sparkline from "./Sparkline";
import {useVoiceStatsFeed,feedLabel} from "../providerFeed";
import {object} from "../settingsTransport";

const fmtClock = (d: Date) =>
  d.toLocaleTimeString("en-GB", { hour12: false });

function useVitalsObservation() {
  const vitals = useHolo((state) => state.vitals);
  const receivedAt = useHolo((state) => state.vitalsReceivedAt);
  const connected = useHolo((state) => state.vitalsConnected);
  const [now,setNow] = useState(Date.now());
  useEffect(() => {
    const tick=()=>setNow(Date.now());
    const timer=setInterval(tick,1000);
    document.addEventListener("visibilitychange",tick);
    return()=>{clearInterval(timer);document.removeEventListener("visibilitychange",tick);};
  },[]);
  const sampleAge = vitals && typeof vitals.ts === "number" ? now/1000-vitals.ts : Infinity;
  const fresh = connected && receivedAt > 0 && now-receivedAt < 6000 && sampleAge >= -5 && sampleAge < 10;
  return {vitals,now,fresh};
}
function measured(value:unknown):number|null {
  return typeof value==="number" && Number.isFinite(value) && value>=0 ? value : null;
}

// ─── TopBarVitals — AUDIT §54 ───────────────────────────────────────────────
// The top bar should carry live vitals at a glance: FPS, GPU%, VRAM.
// Compact mono chips; values go warn/alert colored when they cross thresholds.
function TopBarVitals() {
  const fps = useHolo((s) => s.fps);
  const {vitals,fresh} = useVitalsObservation();
  const gpu = fresh ? measured(vitals?.gpu.util) : null;
  const vramMb = fresh ? measured(vitals?.gpu.vram_used_mb) : null;
  const vram = vramMb !== null ? `${(vramMb / 1024).toFixed(2)}G` : "--";
  const chip: CSSProperties = {
    fontSize: 10, letterSpacing: "0.03em", padding: "2px 8px",
    border: "1px solid var(--glass-border)",
  };
  return (
    <>
      <span className="mono" style={{ ...chip, color: fps < 24 ? "var(--alert)" : "var(--text-dim)" }} title="render framerate">
        FPS {fps}
      </span>
      <span className="mono" style={{ ...chip, color: gpu !== null && gpu > 90 ? "var(--warn)" : "var(--text-dim)" }} title="GPU utilization">
        GPU {gpu !== null ? `${gpu}%` : fresh ? "Unknown" : "stale"}
      </span>
      <span className="mono" style={{ ...chip, color: "var(--text-dim)" }} title="GPU memory in use">
        VRAM {vram}
      </span>
    </>
  );
}

// ─── TopBar ─────────────────────────────────────────────────────────────────
export function TopBar() {
  const persona = useHolo((s) => s.persona);
  const lifeState = useHolo((s) => s.lifeState);
  const projected = useHolo((s) => s.projected);
  const uiMode = useHolo((s) => s.uiMode);
  const shellDensity = useHolo((s) => s.shellDensity);
  // AUDIT §35/§36 — STATE (what she is doing) is distinct from MODE (how she
  // is drawn). P2 — the living state machine now owns this: lifeState is the
  // full OFFLINE/BOOTING/…/INTERRUPTED/ERROR truth, derived in the store.
  // BUILDING still rides the projection window.
  const building = projected !== null && Date.now() - projected.ts < 6000;
  const state = building ? "BUILDING" : lifeState;
  // P3g — view badge + tier when the mind graph is active
  const graphView = useHolo((s) => s.graphView);
  const graphTier = useHolo((s) => s.graphTier);
  const graphStats = useHolo((s) => s.graphStats);
  const uptimeS = useHolo((s) => s.uptimeS);
  const wsConnected = useHolo((s) => s.wsConnected);
  const sessionStart = useHolo((s) => s.sessionStart);
  const latHist = useHolo((s) => s.latHist);
  const [clock, setClock] = useState(fmtClock(new Date()));

  useEffect(() => {
    const t = setInterval(() => setClock(fmtClock(new Date())), 1000);
    return () => clearInterval(t);
  }, []);

  const name = persona === "zero_two" ? "ZERO TWO" : "MOONLIGHT";
  const pcolor = persona === "zero_two" ? "var(--zero-two)" : "var(--moonlight)";
  const upH = Math.floor(uptimeS / 3600);
  const upM = Math.floor((uptimeS % 3600) / 60);
  const uptime = uptimeS > 0 ? `${upH}h${String(upM).padStart(2, "0")}m` : "--";

  // session awareness — how long THIS UI session has been alive + avg turn latency
  const sessS = Math.max(0, Math.floor(Date.now() / 1000 - sessionStart));
  const sessM = Math.floor(sessS / 60);
  const sessLabel = sessM >= 60 ? `${Math.floor(sessM / 60)}h${String(sessM % 60).padStart(2, "0")}m` : `${sessM}m`;
  const avgLat = latHist.length
    ? Math.round(latHist.reduce((a, b) => a + b, 0) / latHist.length)
    : null;

  return (
    <div className="shard" style={{ display: "flex", alignItems: "center", gap: 18, padding: "8px 16px" }}>
      <span className="head-font" style={{ fontSize: 15, fontWeight: 550, letterSpacing: "-0.01em", color: "var(--text)" }}>
        MOONLIGHT OS
      </span>
      <a className="micro-label" href="?view=mission" style={{ color: "var(--cyan)", whiteSpace: "nowrap" }}>Mission Control ↗</a>
      <span className="mono" style={{ fontSize: 13, color: "var(--text-dim)" }}>{clock}</span>
      {/* AUDIT §36 — MODE and STATE are different things; label them
          separately instead of letting "WAVE" read like a system state.
          STATE gains BUILDING while a construct is being projected (§35). */}
      <span
        className="mono"
        role="status"
        aria-label={`state: ${state.toLowerCase()}`}
        style={{
          fontSize: 10, letterSpacing: "0.03em", padding: "2px 8px",
          border: "1px solid var(--glass-border)",
          // AUDIT §56 — the CURRENT STATE is primary information: full-bright
          // text, not the quiet-metadata cyan.
          color: state === "BUILDING" ? "var(--warn)" : state === "ERROR" ? "var(--alert)" : "var(--text)",
          borderColor: state === "ERROR" ? "var(--alert)" : undefined,
        }}
        title="system state — what she is doing right now"
      >
        {state}
      </span>
      {/* P3g — mind-graph view badge: PERSONA/GLOBAL/WARP + tier + counts.
          Only shown when the graph is out of PERSONA view (no noise at rest). */}
      {graphView !== "PERSONA" && (
        <span
          className="mono"
          role="status"
          aria-label={`graph view: ${graphView.toLowerCase()}`}
          title="mind graph — G to enter/leave global view"
          style={{
            fontSize: 10, letterSpacing: "0.03em", padding: "2px 8px",
            border: "1px solid var(--glass-border)",
            color: graphView === "WARP" ? "var(--warn)" : "var(--violet, #C4B5FD)",
          }}
        >
          {graphView} · {graphTier} · {graphStats.nodes}N {graphStats.edges}E {graphStats.fps}FPS
        </span>
      )}
      <span className="mono" style={{ fontSize: 10, color: "var(--text-dim)" }}>UP {uptime}</span>
      <span className="mono" style={{ fontSize: 10, color: "var(--text-dim)" }} title="this UI session">SESS {sessLabel}</span>
      {avgLat !== null && (
        <span className="mono" style={{ fontSize: 10, color: avgLat < 2000 ? "var(--ok)" : avgLat < 5000 ? "var(--warn)" : "var(--alert)" }} title="average total turn latency this session">
          AVG {avgLat}ms
        </span>
      )}
      <span className="mono" style={{ fontSize: 10, color: "var(--text-dim)", display: "flex", alignItems: "center", gap: 4 }}>
        <span style={{ width: 6, height: 6, borderRadius: "50%", background: wsConnected ? "var(--ok)" : "var(--alert)" }} />
        WS
      </span>
      {/* AUDIT §36 — MODE chip: how she is drawn (renderer), not what she is doing.
          §56 — current mode is primary info: cyan, not dim gray. */}
      <span className="mono" style={{ fontSize: 10, color: "var(--cyan)" }} title="render mode — how she is drawn [V]">MODE {uiMode.toUpperCase()}</span>
      {/* AUDIT §54 — live vitals at a glance: FPS / GPU% / VRAM */}
      <TopBarVitals />
      {/* AUDIT §03 — shell density: which panel tier is visible. Clickable,
          mirrors the [D] hotkey (P58/P60 discoverability pattern). */}
      <button
        onClick={() => {
          const cur = useHolo.getState().shellDensity;
          const next = cur === "focus" ? "standard" : cur === "standard" ? "debug" : "focus";
          useHolo.getState().setShellDensity(next);
        }}
        title="shell density — which panels are visible [D]"
        aria-label="cycle shell density"
        className="mono"
        style={{
          fontSize: 10, letterSpacing: "0.03em", padding: "2px 8px",
          border: "1px solid var(--glass-border)", background: "transparent",
          color: shellDensity === "debug" ? "var(--warn)" : shellDensity === "focus" ? "var(--moonlight)" : "var(--text-dim)",
          cursor: "pointer",
        }}
      >
        {shellDensity.toUpperCase()}
      </button>
      {/* P60: clickable help — the [?] overlay was hotkey-only before */}
      <button
        onClick={() => useHolo.getState().setHelpOpen(true)}
        title="keyboard shortcuts [?]"
        aria-label="keyboard shortcuts"
        aria-haspopup="dialog"
        className="mono"
        style={{
          fontSize: 11, color: "var(--cyan)", background: "transparent",
          border: "1px solid var(--glass-border)", borderRadius: 6,
          width: 20, height: 20, lineHeight: "16px", cursor: "pointer",
          padding: 0, display: "flex", alignItems: "center", justifyContent: "center",
        }}
      >
        ?
      </button>
      <span className="head-font" style={{ marginLeft: "auto", fontSize: 14, fontWeight: 550, letterSpacing: "-0.01em", color: pcolor }}>
        {name}
      </span>
    </div>
  );
}

// ─── Vitals: VRAM bar + service dots ────────────────────────────────────────
export function Vitals() {
  const {vitals,fresh,now} = useVitalsObservation();
  const services = useHolo((s) => s.services);
  const serviceObservedAt = useHolo((s) => s.serviceObservedAt);
  const vramHist = useHolo((s) => s.vramHist);
  const used = measured(vitals?.gpu.vram_used_mb);
  const total = measured(vitals?.gpu.vram_total_mb);
  const budget = measured(vitals?.gpu.vram_budget_mb);
  const pct = total && used!==null ? Math.min(100,(used/total)*100) : 0;
  const overBudget = used!==null && budget!==null && used>budget;
  const dots:Array<[string,keyof ServiceState]>=[["ENG","engine"],["TTS","tts"],["FAST","fast"],["ASR","asr"],["RTR","router"]];
  return (
    <div className="shard" style={{width:230}} data-testid="local-resource-card">
      <div className="micro-label" style={{marginBottom:6,display:"flex",justifyContent:"space-between"}}>
        <span>LOCAL GPU · VRAM</span>
        <span data-testid="resource-feed-status" style={{color:fresh?"var(--ok)":"var(--warn)"}}>{fresh?"LIVE":vitals?"STALE":"UNAVAILABLE"}</span>
      </div>
      <div role="meter" aria-label="VRAM usage" aria-valuenow={used!==null&&total?Math.round(pct):undefined}
           aria-valuemin={0} aria-valuemax={100} style={{height:6,background:"var(--surface-3)",position:"relative"}}>
        <div style={{height:"100%",width:`${pct}%`,background:overBudget?"var(--alert)":"var(--cyan)"}}/>
        {budget!==null && !!total && <div style={{position:"absolute",top:-2,bottom:-2,left:`${Math.min(100,budget/total*100)}%`,width:1,background:"var(--warn)"}}/>}
      </div>
      <div className="mono" style={{fontSize:11,marginTop:4}}>
        {used??"Unknown"} / {total??"Unknown"} MiB
        {budget!==null && <span style={{color:"var(--text-dim)"}}> · budget {budget}</span>}
      </div>
      <div className="mono" style={{fontSize:11,color:"var(--text-dim)"}}>
        GPU {measured(vitals?.gpu.util)??"Unknown"}% · {measured(vitals?.gpu.temp)??"Unknown"}°C
      </div>
      {!fresh && vitals && <div className="micro-label">Last confirmed resource reading</div>}
      <div style={{marginTop:6,borderTop:"1px solid var(--glass-border)",paddingTop:4}}>
        <div className="micro-label" style={{marginBottom:2}}>VRAM · RECENT SAMPLES</div>
        <Sparkline data={vramHist} width={214} height={22} color={overBudget?"var(--alert)":"var(--cyan)"}
                   min={0} max={total??undefined} label="Historical local VRAM samples"/>
      </div>
      <div style={{display:"flex",gap:10,marginTop:8}}>
        {dots.map(([label,key])=>{
          const known=now-(serviceObservedAt[key]||0)<10000;
          return <span key={key} className="mono" title={known?(services[key]?"Last check reachable":"Last check unavailable"):"Service check stale or unavailable"}
                       style={{fontSize:9,color:"var(--text-dim)",display:"flex",alignItems:"center",gap:3}}>
            <span style={{width:6,height:6,borderRadius:"50%",background:!known?"var(--text-faint)":services[key]?"var(--ok)":"var(--alert)"}}/>{label}
          </span>;
        })}
      </div>
    </div>
  );
}

// ─── WakeMeter: live scores vs threshold ────────────────────────────────────
export function WakeMeter() {
  const feed = useVoiceStatsFeed();
  const data = feed.data || {};
  const wake = object(data.wake), words = object(data.wake_words), capture = object(data.capture);
  const scores = object(wake.last_scores), thresholds = object(wake.threshold);
  const rms = measured(capture.rms);
  const [history,setHistory] = useState<number[]>([]);
  useEffect(()=>{
    const value=measured(object(feed.data?.capture).rms);
    if(value!==null)setHistory(previous=>[...previous,value].slice(-45));
  },[feed.data]);
  const personas: PersonaId[] = ["moonlight","zero_two"];
  return <div className="shard" style={{width:230}} data-testid="wake-settings-card" aria-label="Wake settings">
    <div className="micro-label" style={{marginBottom:6}}>VOICE WAKE · RMS {rms===null?"Unknown":rms.toFixed(3)}</div>
    <div className="mono" style={{fontSize:9,color:feed.status==="live"?"var(--ok)":"var(--warn)",marginBottom:6}} data-testid="wake-feed-status">{feedLabel(feed)}</div>
    {feed.status!=="live" && feed.data && <div className="micro-label">Last confirmed wake settings · stale</div>}
    {personas.map(persona=>{
      const score=measured(scores[persona]), threshold=measured(thresholds[persona]);
      const phrases=Array.isArray(words[persona])?(words[persona] as unknown[]).filter((item):item is string=>typeof item==="string").slice(0,8).join(", ").slice(0,180):"";
      const hot=score!==null && threshold!==null && score>=threshold;
      return <div key={persona} style={{marginBottom:6}}>
        <div className="mono" style={{fontSize:9,color:hot?"var(--warn)":"var(--text-dim)"}}>
          {persona==="zero_two"?"ZERO TWO":"MOONLIGHT"} · <span data-testid={"wake-phrase-"+persona}>{phrases||"Phrases not reported"}</span>
        </div>
        <div className="mono" style={{fontSize:9,color:"var(--text-dim)"}}>Score {score===null?"Unknown":score.toFixed(3)} · threshold {threshold===null?"Unknown":threshold.toFixed(2)}</div>
        <div role="meter" aria-label={(persona==="zero_two"?"Zero Two":"Moonlight")+" wake score"}
             aria-valuenow={score===null?undefined:Math.round(score*100)} aria-valuemin={0} aria-valuemax={100}
             style={{height:4,background:"var(--surface-3)",position:"relative"}}>
          <div style={{height:"100%",width:`${score===null?0:Math.min(100,score*100)}%`,background:hot?"var(--warn)":"var(--moonlight)"}}/>
          {threshold!==null && <div style={{position:"absolute",top:-2,bottom:-2,left:`${Math.min(100,threshold*100)}%`,width:1,background:"var(--alert)"}}/>}
        </div>
      </div>;
    })}
    <div style={{marginTop:6,borderTop:"1px solid var(--glass-border)",paddingTop:4}}>
      <div className="micro-label" style={{marginBottom:2}}>RMS · RECENT MEASURED SAMPLES</div>
      <Sparkline data={history} width={214} height={22} color="var(--warn)" min={0} label="Historical voice capture RMS samples"/>
    </div>
  </div>;
}

// ─── Transcript: rolling partial + LLM tokens + final boxed ─────────────────
export function Transcript() {
  const partial = useHolo((s) => s.partial);
  const transcript = useHolo((s) => s.transcript);
  const llmTokens = useHolo((s) => s.llmTokens);
  const phase = useHolo((s) => s.phase);

  return (
    <div className="shard" style={{ width: 420, minHeight: 74 }}>
      <div className="micro-label" style={{ marginBottom: 6 }}>TRANSCRIPT</div>
      {partial && (
        <div className="mono" style={{ fontSize: 13, color: "var(--cyan)", opacity: 0.8 }}>
          ▸ {partial}<span className="caret">_</span>
        </div>
      )}
      {llmTokens && (
        <div className="mono" style={{ fontSize: 12, color: "var(--moonlight)", marginTop: 2 }}>
          {llmTokens}
        </div>
      )}
      {transcript && !partial && (
        <div style={{ border: "1px solid var(--glass-border)", padding: "4px 8px", marginTop: 2 }}>
          <span className="mono" style={{ fontSize: 13, color: "var(--text)" }}>{transcript}</span>
        </div>
      )}
      {!partial && !transcript && !llmTokens && (
        <div className="mono" style={{ fontSize: 11, color: "var(--text-dim)" }}>
          {phase === "LISTENING" ? "listening…" : "awaiting speech"}
        </div>
      )}
    </div>
  );
}

// ─── EventTicker: last 20 events ────────────────────────────────────────────
const EVENT_COLOR: Record<string, string> = {
  wake: "var(--warn)", asr: "var(--cyan)", llm: "var(--moonlight)",
  tts: "var(--ok)", interrupt: "var(--alert)", reject: "var(--alert)",
};
function eventColor(name: string): string {
  const n = name.toLowerCase();
  for (const k of Object.keys(EVENT_COLOR)) if (n.includes(k)) return EVENT_COLOR[k];
  return "var(--text-dim)";
}

export function EventTicker() {
  const events = useHolo((s) => s.events);
  // AUDIT §58 — rate lives in the header: events in the last 60s
  const now = Date.now() / 1000;
  const rate = events.filter((e) => now - e.ts < 60).length;
  return (
    <div className="shard" style={{ width: 300, maxHeight: 240, overflow: "hidden" }}>
      <div className="micro-label" style={{ marginBottom: 6, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <span>EVENT STREAM</span>
        <span className="mono" style={{ fontSize: 9, color: rate > 0 ? "var(--cyan)" : "var(--text-faint)" }}>
          {rate}/min
        </span>
      </div>
      <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
        {events.slice(0, 20).map((e) => (
          <div key={e.id} className="mono" style={{ fontSize: 10, display: "flex", gap: 8, color: eventColor(e.name) }}>
            <span style={{ color: "var(--text-dim)" }}>
              {new Date(e.ts * 1000).toLocaleTimeString("en-GB", { hour12: false })}
            </span>
            <span>{e.name}</span>
          </div>
        ))}
        {events.length === 0 && (
          <div className="mono" style={{ fontSize: 10, color: "var(--text-dim)", lineHeight: 1.7 }}>
            her story starts with your first conversation — events will appear here
          </div>
        )}
      </div>
    </div>
  );
}

// ─── LatencyPanel: last turn + p95 + stage waterfall ────────────────────────
const STAGE_LABEL: Record<string, string> = {
  asr: "ASR", llm_ttft: "LLM·TTFT", llm: "LLM", tts: "TTS",
  wake: "WAKE", vad: "VAD", synth: "SYNTH",
};
function stageColor(k: string): string {
  if (k.includes("asr")) return "var(--cyan)";
  if (k.includes("llm")) return "var(--moonlight)";
  if (k.includes("tts") || k.includes("synth")) return "var(--ok)";
  return "var(--warn)";
}

export function LatencyPanel() {
  const latency = useHolo((s) => s.latency);
  const turns = useHolo((s) => s.turns);
  const latHist = useHolo((s) => s.latHist);
  const ms = (v: number | null) => (v === null ? "--" : `${Math.round(v)}ms`);

  // latest turn with at least one NON-ZERO stage → waterfall
  // (some turns carry stage_ms with all-zero values — skip those)
  const hasStage = (t: { stageMs: Record<string, number> }) =>
    Object.values(t.stageMs).some((v) => typeof v === "number" && v > 0);
  const lastStaged = turns.find(hasStage);
  const stages = lastStaged
    ? Object.entries(lastStaged.stageMs).filter(([, v]) => typeof v === "number" && v > 0)
    : [];
  const stageTotal = stages.reduce((a, [, v]) => a + v, 0);

  return (
    <div className="shard" style={{ width: 230 }}>
      {/* AUDIT §58 — the headline number lives in the header */}
      <div className="micro-label" style={{ marginBottom: 6, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <span>PAST RESPONSES · LAST / P95</span>
        <span className="mono" style={{ fontSize: 9, color: latency.last?.total != null ? "var(--moonlight)" : "var(--text-faint)" }}>
          {ms(latency.last?.total ?? null)}
        </span>
      </div>
      {(["ack", "first_audio", "total"] as const).map((k) => (
        <div key={k} className="mono" style={{ fontSize: 11, display: "flex", justifyContent: "space-between", color: "var(--text)" }}>
          <span style={{ color: "var(--text-dim)" }}>{k.toUpperCase()}</span>
          <span>{ms(latency.last?.[k] ?? null)} <span style={{ color: "var(--cyan)" }}>{ms(latency.p95[k])}</span></span>
        </div>
      ))}
      {/* total latency trend — last 40 turns */}
      <div style={{ marginTop: 6, borderTop: "1px solid var(--glass-border)", paddingTop: 4 }}>
        <div className="micro-label" style={{ marginBottom: 2 }}>TOTAL · LAST 40 TURNS</div>
        <Sparkline data={latHist} width={214} height={22} color="var(--moonlight)" min={0} label={`turn latency trend, latest ${Math.round(latHist[latHist.length - 1] ?? 0)} ms`} />
      </div>

      {/* stage waterfall — real pipeline breakdown from VoiceLoopComplete.stage_ms */}
      {stages.length > 0 && (
        <div style={{ marginTop: 8, borderTop: "1px solid var(--glass-border)", paddingTop: 6 }}>
          <div className="micro-label" style={{ marginBottom: 5 }}>LAST TIMED RESPONSE · STAGES</div>
          {/* stacked bar — each stage is a labeled meter segment */}
          <div style={{ display: "flex", height: 8, width: "100%", overflow: "hidden", marginBottom: 5 }}>
            {stages.map(([k, v]) => (
              <div
                key={k}
                role="meter"
                aria-label={`${STAGE_LABEL[k.replace(/_ms$/, "")] ?? k} latency`}
                aria-valuenow={Math.round(v)}
                aria-valuemin={0}
                aria-valuemax={Math.round(stageTotal)}
                title={`${STAGE_LABEL[k.replace(/_ms$/, "")] ?? k} ${Math.round(v)}ms`}
                style={{ width: `${(v / stageTotal) * 100}%`, background: stageColor(k), opacity: 0.85 }}
              />
            ))}
          </div>
          {stages.map(([k, v]) => (
            <div key={k} className="mono" style={{ fontSize: 9, display: "flex", justifyContent: "space-between", color: "var(--text-dim)" }}>
              <span style={{ display: "flex", alignItems: "center", gap: 5 }}>
                <span style={{ width: 6, height: 6, background: stageColor(k) }} />
                {STAGE_LABEL[k.replace(/_ms$/, "")] ?? k}
              </span>
              <span style={{ color: "var(--text)" }}>{v >= 1000 ? `${(v / 1000).toFixed(2)}s` : `${Math.round(v)}ms`}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// ─── Controls: uiMode toggle [V], fps, EXPERIMENTAL (off by default) ────────
export function Controls() {
  const uiMode = useHolo((s) => s.uiMode);
  const fps = useHolo((s) => s.fps);
  const frameMs = useHolo((s) => s.frameMs);
  const drawPoints = useHolo((s) => s.drawPoints);
  const drawTris = useHolo((s) => s.drawTris);
  const drawCalls = useHolo((s) => s.drawCalls);
  const quality = useHolo((s) => s.quality);
  const qualityTier = useHolo((s) => s.qualityTier);
  const setQuality = useHolo((s) => s.setQuality);
  const autoAscii = useHolo((s) => s.autoAscii);
  const shellDensity = useHolo((s) => s.shellDensity);
  const [experimental, setExperimental] = useState(false);
  const [voices, setVoices] = useState<string>("");
  const [testWakeMsg, setTestWakeMsg] = useState<string>("");

  // P58: clickable mode switch — modes were hotkey-only before, so users
  // who didn't know [V]/[A]/[W] couldn't switch. Buttons mirror the hotkeys.
  // BLUEPRINT #6 — route through setUiMode so every switch gets the
  // DISSOLVE → REFORM transition (not just a hard swap).
  const setMode = (m: "holo" | "ascii" | "wave") => {
    useHolo.getState().setUiMode(m);
    useHolo.setState({ autoAscii: false });
  };

  // keyboard: V cycles uiMode, A forces ascii, W forces wave
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      const s = useHolo.getState();
      if (e.key === "v" || e.key === "V") {
        // cycle: holo → ascii → wave → holo
        const next = s.uiMode === "holo" ? "ascii" : s.uiMode === "ascii" ? "wave" : "holo";
        s.setUiMode(next); useHolo.setState({ autoAscii: false });
      } else if (e.key === "a" || e.key === "A") {
        s.setUiMode("ascii"); useHolo.setState({ autoAscii: false });
      } else if (e.key === "w" || e.key === "W") {
        s.setUiMode("wave"); useHolo.setState({ autoAscii: false });
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // EXPERIMENTAL — pre-existing endpoints only
  const getVoices = async () => {
    try {
      const r = await fetch("/tts/voices");
      const d = await r.json();
      setVoices(Object.keys(d).join(", "));
    } catch {
      setVoices("error");
    }
  };
  const testWake = async (persona: PersonaId) => {
    try {
      const r = await fetch(`/engine/voice/test_wake?persona=${persona}`, { method: "POST" });
      setTestWakeMsg(`${r.status} ${persona}`);
    } catch {
      setTestWakeMsg("error");
    }
  };

  return (
    <div className="shard" style={{ width: 230 }}>
      {/* AUDIT §23/§24 — this panel is interactive (mode buttons, debug
          toggles), so "READ-ONLY" was a lie. Renamed CORE CONTROL and
          organized into MODE / RENDER groups. The ascii-style (CIRCLE/
          PERSONA) buttons that used to live here duplicated the floating
          VISUAL bar — removed (§23 "duplicated controls"). */}
      <div className="micro-label" style={{ marginBottom: 6 }}>CORE CONTROL</div>

      {/* MODE — how she is drawn */}
      <div className="micro-label" style={{ marginTop: 2, color: "var(--text-dim)" }}>MODE</div>
      <div style={{ display: "flex", gap: 4, marginTop: 3 }}>
        {(["holo", "ascii", "wave"] as const).map((m) => (
          <button
            key={m}
            onClick={() => setMode(m)}
            aria-pressed={uiMode === m}
            className="mono"
            style={{
              ...btn, flex: 1,
              color: uiMode === m ? "var(--cyan)" : "var(--text-dim)",
              borderColor: uiMode === m ? "var(--cyan)" : undefined,
              background: uiMode === m ? "var(--surface-3)" : undefined, borderRadius: 6,
            }}
          >
            {m.toUpperCase()}
          </button>
        ))}
      </div>
      {autoAscii && <div className="mono" style={{ fontSize: 9, color: "var(--warn)", marginTop: 3 }}>auto-fallback to ascii (low fps)</div>}

      {/* RENDER — live performance readout. AUDIT §37: FPS alone is not
          enough — show frame time so a 39fps/25.6ms drop is legible.
          §74: frame time against the 60fps budget (16.6ms).
          §73: live entity counts from the renderer. */}
      <div className="micro-label" style={{ marginTop: 8, color: "var(--text-dim)" }}>RENDER</div>
      <div className="mono" style={{ fontSize: 11, color: "var(--text)", marginTop: 3 }}>
        FPS <span style={{ color: fps < 24 ? "var(--alert)" : "var(--ok)" }}>{fps}</span>
        <span style={{ color: "var(--text-dim)" }}> · </span>
        <span style={{ color: frameMs > 41 ? "var(--alert)" : frameMs > 16.6 ? "var(--warn)" : "var(--text-dim)" }}>
          {frameMs.toFixed(1)}ms / 16.6ms
        </span>
      </div>
      <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)", marginTop: 3, lineHeight: 1.6 }}>
        pts {drawPoints.toLocaleString()} · tris {drawTris.toLocaleString()} · calls {drawCalls}
      </div>

      {/* QUALITY — AUDIT §38. AUTO steps the tier with sustained fps
          (decorative layers first, §39); a manual pick pins it. The resolved
          tier is shown so AUTO's decisions are visible, not invisible. */}
      <div className="micro-label" style={{ marginTop: 8, color: "var(--text-dim)" }}>QUALITY</div>
      <div style={{ display: "flex", gap: 4, marginTop: 3 }}>
        {(["auto", "low", "med", "high", "ultra"] as const).map((q) => (
          <button
            key={q}
            onClick={() => setQuality(q)}
            aria-pressed={quality === q}
            className="mono"
            style={{
              ...btn, flex: 1,
              color: quality === q ? "var(--cyan)" : "var(--text-dim)",
              borderColor: quality === q ? "var(--cyan)" : undefined,
              background: quality === q ? "var(--surface-3)" : undefined, borderRadius: 6,
            }}
          >
            {q.toUpperCase()}
          </button>
        ))}
      </div>
      {quality === "auto" && (
        <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)", marginTop: 3 }}>
          tier: {qualityTier.toUpperCase()} (auto)
        </div>
      )}

      <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)", marginTop: 6, lineHeight: 1.5 }}>
        [V] cycle mode · [A] ascii · [W] wave · [D] shell density
      </div>

      {/* AUDIT §25 — experimental toggles are engineering switches; group
          them under DEBUG and only surface them in debug shell density, so
          the default view isn't cluttered with raw switches. */}
      {shellDensity === "debug" && (
        <>
          <div className="micro-label" style={{ marginTop: 10, color: "var(--warn)" }}>DEBUG</div>
          <label className="mono" style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 10, color: "var(--text-dim)", cursor: "pointer", marginTop: 4 }}>
            <input type="checkbox" checked={experimental} onChange={(e) => setExperimental(e.target.checked)} style={{ accentColor: "var(--warn)" }} />
            experimental control
          </label>
          {experimental && (
            <div style={{ display: "flex", flexDirection: "column", gap: 5, marginTop: 6, paddingLeft: 6, borderLeft: "1px solid var(--glass-border)" }}>
              <button onClick={getVoices} className="mono" style={{ fontSize: 10, padding: "3px 6px", border: "1px solid var(--glass-border)", background: "transparent", color: "var(--text-dim)", cursor: "pointer", textAlign: "left" }}>
                GET /tts/voices
              </button>
              {voices && <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)", wordBreak: "break-all" }}>{voices}</div>}
              <div style={{ display: "flex", gap: 4 }}>
                <button onClick={() => testWake("moonlight")} className="mono" style={{ flex: 1, fontSize: 10, padding: "3px 4px", border: "1px solid var(--glass-border)", background: "transparent", color: "var(--moonlight)", cursor: "pointer" }}>
                  wake: moon
                </button>
                <button onClick={() => testWake("zero_two")} className="mono" style={{ flex: 1, fontSize: 10, padding: "3px 4px", border: "1px solid var(--glass-border)", background: "transparent", color: "var(--zero-two)", cursor: "pointer" }}>
                  wake: zt
                </button>
              </div>
              {testWakeMsg && <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)" }}>{testWakeMsg}</div>}
            </div>
          )}
        </>
      )}
    </div>
  );
}

const btn: React.CSSProperties = {
  fontSize: 10, padding: "3px 8px", background: "var(--surface-2)",
  border: "1px solid var(--border-standard)", color: "var(--text-dim)", cursor: "pointer",
  borderRadius: 6,
};
