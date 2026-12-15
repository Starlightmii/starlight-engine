import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import "./mission.css";
import ApprovalControls from "./ApprovalControls";
import ProviderSettings from "./ProviderSettings";
import PipelineSettings from "./PipelineSettings";
import {useProviderFeed,feedLabel,MODES,readTelemetry,telemetryOlder,type Telemetry} from "./providerFeed";

type Persona = "moonlight" | "zero_two";
type Mood = "live" | "waiting" | "offline";
type MapObject = Record<string, unknown>;
type Activity = {
  id: string; persona: string; label: string; phase: string; status: string;
  time: number; milliseconds?: number; provider?: string; model?: string;
};
type Snapshot = {
  active: Activity[]; recent: Activity[]; tasks?: number; tools?: number;
  provider?: string; model?: string; mode?: string; telemetry: Telemetry;
  sleeping?: boolean; wakeListener?: boolean;
  desktop?: boolean; pending: { id: string; expires?: number }[] | null;
};
type Detail = { micMuted?: boolean; postWake?: boolean; speaking?: boolean; persona?: Persona; statsLive?: boolean; voicesLive?: boolean; receivedAt?: number; telemetry?: Telemetry; voices: { id: string; label: string; loaded?: boolean }[] };
type Turn = {
  id: number; sentAt: number; persona: Persona; text: string;
  status: "waiting" | "complete" | "unconfirmed"; reply?: string;
};

const LABEL = { moonlight: "Moonlight", zero_two: "Zero Two" };
const PERSONA = { moonlight: "Calm · precise · curious", zero_two: "Bold · playful · direct" };
const TRANSITIONS = [
  { icon: "/", label: "Request", states: ["task"] },
  { icon: "◇", label: "Reasoning", states: ["reasoning", "generating", "planning", "answering", "reviewing"] },
  { icon: "▥", label: "Using tools", states: ["tool"] },
  { icon: "↗", label: "Reply ready", states: ["completed"] },
];
const EXAMPLES = [
  { label: "System status", prompt: "Check my Linux system status and summarize CPU, memory, and disk." },
  { label: "Find VLC", prompt: "Find VLC in the installed desktop apps. Do not open it." },
  { label: "Build an app", prompt: "Build a small local Pomodoro web app in your workspace and verify it works." },
];
const STATUSES: Record<string, string> = {
  running: "Running", completed: "Complete", approval: "Needs review",
  partial: "Partial", cancelled: "Cancelled", error: "Failed",
};

function object(value: unknown): MapObject {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as MapObject : {};
}
function string(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value : fallback;
}
function finite(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}
function bool(value: unknown): boolean | undefined {
  return typeof value === "boolean" ? value : undefined;
}
function persona(value: unknown): Persona | undefined {
  return value === "moonlight" || value === "zero_two" ? value : undefined;
}
function array(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}
function rows(raw: unknown): Activity[] {
  return array(raw).flatMap((item) => {
    const x = object(item);
    const id = string(x.id);
    const time = finite(x.at) ?? finite(x.updated);
    if (!id || time === undefined) return [];
    return [{
      id, time, persona: string(x.persona), phase: string(x.phase, "task"),
      provider: string(x.provider), model: string(x.display_model || x.model),
      label: string(x.label, "Engine operation"), status: string(x.status, "running"), milliseconds: finite(x.ms),
    }];
  });
}
function metric(n: number | undefined): string {
  return n === undefined ? "—" : n.toLocaleString();
}
function time(ms: number): string {
  return new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(ms);
}
function duration(ms: number | undefined): string {
  if (ms === undefined) return "—";
  return ms < 1000 ? Math.round(ms) + " ms" : (ms / 1000).toFixed(1) + " s";
}
function formatActivity(raw: unknown): Snapshot {
  const d = object(raw);
  if (!Array.isArray(d.active) || !Array.isArray(d.recent)) throw new Error("Activity data was not returned.");
  const counts = object(d.counts), assistant = object(d.assistant), provider = object(d.provider);
  const desktop = object(d.desktop);
  return {
    telemetry: readTelemetry(raw),
    active: rows(d.active), recent: rows(d.recent).reverse().slice(0, 12),
    tasks: finite(counts.tasks), tools: finite(counts.tools),
    provider: string(provider.provider), model: string(provider.model), mode: string(provider.agent_mode),
    sleeping: bool(assistant.sleeping), wakeListener: bool(assistant.wake_listener),
    desktop: bool(desktop.connected),
    pending: Array.isArray(d.pending_approvals) ? d.pending_approvals.flatMap((r) => {
      const entry = object(r);
      const id = string(entry.id);
      return /^[a-f0-9]{12}$/.test(id) ? [{ id, expires: finite(entry.expires) }] : [];
    }) : null,
  };
}
async function json(url: string, signal: AbortSignal, init: RequestInit = {}): Promise<unknown> {
  const response = await fetch(url, { ...init, signal, cache: "no-store", credentials: "same-origin" });
  const responseType = response.headers.get("content-type") || "";
  let body: unknown;
  if (responseType.includes("application/json")) body = await response.json();
  if (!response.ok) {
    const why = string(object(body).error);
    throw new Error(why ? why.slice(0, 240) : "The local service returned HTTP " + response.status + ".");
  }
  if (body === undefined) throw new Error("The local service did not return JSON.");
  return body;
}

/** Only one request per feed; suspend recurring work in a hidden tab. */
function usePoll<T>(
  get: (signal: AbortSignal) => Promise<T>, delay: number, onValue: (v: T) => void, onFailure?: () => void,
) {
  const current = useRef({ get, delay, onValue, onFailure });
  current.current = { get, delay, onValue, onFailure };
  useEffect(() => {
    let stopped = false, running = false, timer: number | undefined, request: AbortController | undefined;
    const tick = async () => {
      if (stopped || running || document.hidden) return;
      running = true;
      request = new AbortController();
      const clock = window.setTimeout(() => request?.abort(), 3500);
      try {
        const value = await current.current.get(request.signal);
        if (!stopped) current.current.onValue(value);
      } catch {
        if (!stopped) current.current.onFailure?.();
      } finally {
        window.clearTimeout(clock);
        request = undefined;
        running = false;
        if (!stopped && !document.hidden) timer = window.setTimeout(tick, current.current.delay);
      }
    };
    const resume = () => {
      window.clearTimeout(timer);
      if (!document.hidden) void tick();
    };
    document.addEventListener("visibilitychange", resume);
    void tick();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      request?.abort();
      document.removeEventListener("visibilitychange", resume);
    };
  }, []);
}

async function getDetail(signal: AbortSignal): Promise<Detail> {
  const [stats, tts] = await Promise.allSettled([
    json("/loop/stats", signal), json("/tts/voices", signal),
  ]);
  const v = object(tts.status === "fulfilled" ? tts.value : undefined);
  const s = object(stats.status === "fulfilled" ? stats.value : undefined);
  const meta = readTelemetry(s);
  const generated = meta.generated_at ? Date.parse(meta.generated_at) : Date.now();
  return {
    statsLive: stats.status === "fulfilled" && Date.now() - generated < 6000,
    voicesLive: tts.status === "fulfilled", receivedAt: Date.now(), telemetry: meta,
    micMuted: bool(s.mic_muted), postWake: s.post_wake === true || object(s.command_buffer).recording === true,
    speaking: object(s.barge_in).is_playing === true || s.worker_speaking === true
      || (typeof s.worker_speaking === "string" && s.worker_speaking.length > 0),
    persona: persona(s.persona) ?? persona(s.last_wake_persona),
    voices: array(v.voices).filter((id): id is string => typeof id === "string").slice(0, 16).map((id) => ({
      id, label: string(object(object(v.personas)[id]).display, id),
      loaded: Array.isArray(v.loaded) ? v.loaded.includes(id) : undefined,
    })),
  };
}

function Crest({ narrow = false }: { narrow?: boolean }) {
  return <svg viewBox="0 0 32 32" width={narrow ? 22 : 27} height={narrow ? 22 : 27} fill="none" aria-hidden="true">
    <path d="M16 2 18.6 13.4 30 16 18.6 18.6 16 30 13.4 18.6 2 16 13.4 13.4Z" fill="currentColor" />
    <path d="M24 4v6M21 7h6" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
  </svg>;
}

function VoiceLog() {
  const [voice, setVoice] = useState<{ connection: Mood; rows: {
    timestamp: number; spoken: string; reply: string; interrupted: boolean; failed: boolean;
  }[] }>({ connection: "waiting", rows: [] });
  usePoll(async (signal) => {
    const data = object(await json("/loop/events", signal));
    if (!Array.isArray(data.events)) throw new Error("Voice history was not returned.");
    return data.events.flatMap((raw) => {
      const event = object(raw), details = object(event.data);
      const timestamp = finite(event.timestamp);
      if (string(event.event).toLowerCase() !== "voiceloopcomplete" || details.text_input === true || timestamp === undefined) return [];
      const spoken = string(details.transcript), reply = string(details.response);
      if (!spoken && !reply) return [];
      return [{ timestamp, spoken, reply, interrupted: details.aborted === true, failed: Boolean(details.error) }];
    }).reverse().slice(0, 5);
  }, 1800, (rows) => setVoice({ connection: "live", rows }),
  () => setVoice((last) => ({ ...last, connection: "offline" })));

  return <section id="mission-voice-log" className="mission-voice-log" aria-label="Recent microphone turns">
    <h3>Recent microphone turns</h3>
    <p>{voice.connection === "waiting" ? "Reading the voice service…"
      : voice.connection === "offline" ? "Voice history is unavailable. Last known turns are kept below."
      : !voice.rows.length ? "No completed microphone turns in the engine's recent history."
      : "From the microphone connected to Starlight's host."}</p>
    {!!voice.rows.length && <ol>{voice.rows.map((r, i) => <li key={r.timestamp + ":" + i}>
      <span className="mission-chat-meta">
        <time>{time(r.timestamp * 1000)}</time>{r.interrupted ? "Interrupted" : r.failed ? "Error reported" : "Complete"}
      </span>
      {r.spoken && <p><b>You</b> {r.spoken}</p>}
      {r.reply && <p><b>Assistant</b> {r.reply}</p>}
    </li>)}</ol>}
  </section>;
}

export default function MissionControl() {
  const providerState = useProviderFeed();
  const activityMetadata = useRef<Telemetry>({});
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [detail, setDetail] = useState<Detail>({ voices: [] });
  const [connection, setConnection] = useState<Mood>("waiting");
  const [seen, setSeen] = useState<number>();
  const [requestedPersona, setRequestedPersona] = useState<Persona>();
  const [speak, setSpeak] = useState(false);
  const [draft, setDraft] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [busy, setBusy] = useState(false);
  const [showVoice, setShowVoice] = useState(false);
  const transcription = useRef<HTMLDivElement>(null);
  const [filter, setFilter] = useState<"all" | "tools">("all");
  const request = useRef<AbortController>();
  const sequence = useRef(0);
  const input = useRef<HTMLTextAreaElement>(null);
  const selected = requestedPersona ?? detail.persona ?? "moonlight";
  const active = snapshot?.active[0];
  const recent = snapshot?.recent ?? [];
  const phase = active?.phase ?? (recent[0]?.status === "completed" && Date.now() - recent[0].time * 1000 < 6000 ? "completed" : "");
  const [currentTurn] = turns.slice(-1);
  const awaitingReview = snapshot?.pending === null ? null : snapshot?.pending ?? [];
  const shown = filter === "tools" ? recent.filter((item) => item.phase === "tool") : recent;
  const status = connection === "offline" ? "Disconnected" : connection === "waiting" ? "Connecting"
    : active ? active.label : snapshot?.sleeping ? "Resting" : busy ? "Working on your request" : "Ready";

  const coreState = connection !== "live" ? connection === "offline" ? "offline" : "sync"
    : detail.statsLive && detail.speaking ? "speaking" : phase === "tool" ? "tool"
    : active || busy ? "thinking" : snapshot?.sleeping ? "resting"
    : detail.statsLive && detail.postWake && detail.micMuted === false ? "listening"
    : awaitingReview?.length ? "review" : "ready";
  const coreLabel = { offline:"Offline", sync:"Syncing", speaking:"Speaking", tool:"Using a tool",
    thinking:"Working", resting:"Resting", listening:"Voice input", review:"Review needed", ready:"Ready" }[coreState];

  usePoll(async (signal) => formatActivity(await json("/loop/activity", signal)), active || busy ? 500 : 1700, (next) => {
    if (telemetryOlder(next.telemetry, activityMetadata.current)) return;
    activityMetadata.current = next.telemetry;
    setSnapshot(next);
    const generated = next.telemetry.generated_at ? Date.parse(next.telemetry.generated_at) : NaN;
    const confirmedAt = Number.isFinite(generated) ? Math.min(Date.now(), generated) : Date.now();
    setSeen(confirmedAt);
    setConnection(Date.now() - confirmedAt > 6000 ? "offline" : "live");
  }, () => setConnection("offline"));
  usePoll(getDetail, 2500, (next) => setDetail((old) => {
    if (telemetryOlder(next.telemetry || {}, old.telemetry || {})) return old;
    return {...next, voices: next.voicesLive ? next.voices : old.voices};
  }), () => setDetail((old) => ({...old, statsLive:false, voicesLive:false})));
  useEffect(() => {
    const check = () => {
      if (seen && Date.now() - seen > 6000) setConnection("offline");
      setDetail((old) => old.receivedAt && Date.now() - old.receivedAt > 6000 && (old.statsLive || old.voicesLive)
        ? {...old,statsLive:false,voicesLive:false} : old);
    };
    const timer = window.setInterval(check, 1000);
    document.addEventListener("visibilitychange", check);
    return () => { window.clearInterval(timer); document.removeEventListener("visibilitychange", check); };
  }, [seen]);
  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    const pane = transcription.current;
    if (pane) pane.scrollTop = pane.scrollHeight;
  }, [turns]);

  const submit = async (e?: FormEvent) => {
    e?.preventDefault();
    const text = draft.trim();
    if (!text || request.current || connection !== "live") return;
    const c = new AbortController();
    request.current = c;
    const id = ++sequence.current;
    setBusy(true);
    setDraft("");
    setTurns((all) => [...all.slice(-11), { id, persona: selected, sentAt: Date.now(), text, status: "waiting" }]);
    const deadline = window.setTimeout(() => c.abort(), 150_000);
    try {
      const result = object(await json("/loop/chat", c.signal, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, persona: selected, speak, wait: true }),
      }));
      const response = string(result.response);
      if (result.status !== "ok" || !response.trim()) {
        throw new Error("The turn returned no complete answer.");
      }
      setTurns((all) => all.map((turn) => turn.id === id ? {
        ...turn, persona: persona(result.persona) ?? selected, reply: response, status: "complete",
      } : turn));
    } catch (error) {
      const reason = c.signal.aborted ? "The browser stopped waiting. The engine may still be working."
        : error instanceof Error ? error.message : "No reply was confirmed.";
      setTurns((all) => all.map((turn) => turn.id === id ? { ...turn, status: "unconfirmed", reply: reason } : turn));
    } finally {
      request.current = undefined;
      window.clearTimeout(deadline);
      setBusy(false);
    }
  };

  const onCommandKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void submit();
    }
  };

  return (
    <div className="mission-root" data-persona={selected}>
      <a className="mission-skip" href="#mission-prompt">Skip to composer</a>
      <div className="mission-shell">
        <header className="mission-top">
          <a href="./" className="mission-brand" aria-label="Starlight Engine home">
            <span className="mission-crest"><Crest /></span>
            <span>STARLIGHT <em>ENGINE</em></span>
          </a>
          <div className="mission-top-right">
            <span className="mission-linkstate" data-state={connection} role="status">
              <i />{connection === "live" ? "Engine online" : connection === "waiting" ? "Connecting" : "Engine offline"}
            </span>
            <a className="mission-outline" href="?view=holo">Hologram <span aria-hidden="true">↗</span></a>
          </div>
        </header>
        {connection === "offline" && <aside className="mission-warning" role="status">
          Engine activity is unreachable. {seen ? "Showing the last confirmed state. " : ""}
          Check the local voice service; requests are not queued.
        </aside>}
        <main className="mission-main" id="mission-main">
          <section className="mission-hero" data-core={coreState} aria-labelledby="mission-heading">
            <div className="mission-hero-body">
              <p className="mission-eyebrow"><span>01</span> / MISSION CONTROL</p>
              <h1 id="mission-heading">{LABEL[selected]}<span>.</span></h1>
              <p className="mission-motto">{PERSONA[selected]}</p>
              <div className="mission-personas" role="group" aria-label="Reply persona">
                {(Object.keys(LABEL) as Persona[]).map((id) =>
                  <button key={id} type="button" aria-pressed={selected === id} onClick={() => setRequestedPersona(id)}>
                    <span className="mission-persona-mark" data-agent={id} />{LABEL[id]}
                  </button>
                )}
              </div>
            </div>
            <div className="mission-orbit" aria-hidden="true">
              <div className="mission-orbit-rim" /><div className="mission-orbit-axis" />
              <div className="mission-orbit-beacon" />
              <div className="mission-orbit-meter">{[0, 1, 2, 3, 4].map((i) => <i key={i} />)}</div>
              <div className="mission-orbit-core"><Crest /></div>
              <span>STELLAR CORE / {coreLabel.toUpperCase()}</span>
            </div>
            <div className="mission-hero-status">
              <span className="mission-eyebrow">ENGINE STATE · <span data-testid="mission-core-mode">{coreLabel}</span></span>
              <strong data-testid="mission-engine-state">{status}</strong>
              <span>{snapshot?.sleeping ? snapshot.wakeListener ? "Wake listener enabled" : "Wake listener unavailable"
                : !detail.statsLive ? "Microphone status stale or unavailable" : detail.micMuted === undefined ? "Microphone status unavailable" : detail.micMuted ? "Microphone muted" : "Microphone unmuted"}</span>
            </div>
          </section>

          <div className="mission-grid">
            <section className="mission-panel mission-dialog" aria-labelledby="mission-chat-heading">
              <div className="mission-panel-top">
                <div><p className="mission-eyebrow">02 / DIRECT LINK</p><h2 id="mission-chat-heading">Conversation</h2></div>
                <div className="mission-input-modes">
                  <label className="mission-speech"><input type="checkbox" checked={speak} onChange={(e) => setSpeak(e.target.checked)} />
                    Speak replies
                  </label>
                  <button type="button" className="mission-outline" aria-expanded={showVoice} aria-controls="mission-voice-log"
                    onClick={() => setShowVoice((open) => !open)}>{showVoice ? "Hide voice log" : "Voice log"}</button>
                </div>
              </div>
              {!turns.length && <div className="mission-chat-empty">
                <p>Make something, ask a question, or hand over a desktop task.</p>
                <div className="mission-prompts">
                  {EXAMPLES.map(({ label, prompt }) => <button type="button" key={label}
                    onClick={() => { setDraft(prompt); input.current?.focus(); }}>{label} <span aria-hidden="true">↗</span></button>)}
                </div>
              </div>}
              {!!turns.length && <div className="mission-transmissions" ref={transcription}>
                {turns.map((turn) => <article className="mission-turn" key={turn.id}>
                  <div className="mission-chat-meta">YOU <time>{time(turn.sentAt)}</time></div>
                  <p className="mission-user-text">{turn.text}</p>
                  {turn.status === "waiting" ? <p className="mission-pending" role="status">Waiting for the engine reply…</p>
                    : <><div className="mission-chat-meta">{turn.status === "unconfirmed" ? "NO CONFIRMED REPLY" : LABEL[turn.persona]}</div>
                    <p className={"mission-reply" + (turn.status === "unconfirmed" ? " mission-pending" : "")}>{turn.reply}</p>
                    {turn.status === "unconfirmed" && <p className="mission-retry-note">Check recent activity before repeating actions.</p>}</>}
                </article>)}
              </div>}
              {showVoice && <VoiceLog />}
              <form className="mission-compose" id="mission-compose" onSubmit={submit} aria-busy={busy}>
                <label className="mission-sr" htmlFor="mission-prompt">Message the assistant</label>
                <textarea ref={input} id="mission-prompt" placeholder={"Message " + LABEL[selected] + "…"}
                  rows={2} maxLength={4000} value={draft} onChange={(e) => setDraft(e.target.value)} onKeyDown={onCommandKey} />
                <div className="mission-compose-footer"><span>Enter to send · Shift+Enter for a new line</span>
                  <button type="submit" disabled={!draft.trim() || busy || connection !== "live"}>
                    {busy ? "Working…" : "Send"} <span aria-hidden="true">↗</span>
                  </button>
                </div>
              </form>
              {currentTurn?.status === "unconfirmed" && <p className="mission-footer-note">This page never retries a desktop request automatically.</p>}
            </section>

            <section className="mission-panel mission-trace" aria-labelledby="mission-trace-heading">
              <div className="mission-panel-top">
                <div><p className="mission-eyebrow">03 / TELEMETRY</p><h2 id="mission-trace-heading">Activity</h2></div>
                <span className="mission-alive">{connection === "live" ? "LIVE" : "LAST KNOWN"}</span>
              </div>
              <ol className="mission-phases" aria-label="Task phases">
                {TRANSITIONS.map(({ icon, label, states }) => <li key={label} data-current={states.includes(phase)}>
                  <span aria-hidden="true">{icon}</span>{label}
                </li>)}
              </ol>
              <div className="mission-metrics">
                <div><strong>{metric(snapshot?.tasks)}</strong><span>Tasks</span></div>
                <div><strong>{metric(snapshot?.tools)}</strong><span>Tool calls</span></div>
                <div><strong>{duration(recent.find((r) => r.phase === "task" && typeof r.milliseconds === "number")?.milliseconds)}</strong><span>Last task</span></div>
              </div>
              <div className="mission-log-head">
                <h3>Recent events</h3>
                <div role="group" aria-label="Filter recent events" className="mission-filters">
                  <button type="button" aria-pressed={filter === "all"} onClick={() => setFilter("all")}>All</button>
                  <button type="button" aria-pressed={filter === "tools"} onClick={() => setFilter("tools")}>Tools</button>
                </div>
              </div>
              {shown.length ? <ol className="mission-events">
                {shown.map((r, i) => <li key={r.id + ":" + r.time + ":" + i} data-status={r.status}>
                  <span className="mission-event-dot" aria-hidden="true" />
                  <div><strong>{r.label}</strong><span>{r.phase} · {STATUSES[r.status] ?? r.status}</span></div>
                  <time>{time(r.time * 1000)}</time>
                </li>)}
              </ol> : <p className="mission-empty">{snapshot ? filter === "tools" ? "No recent tool calls." : "No activity yet." : "Waiting for engine data."}</p>}
            </section>
          </div>

          <div className="mission-systems">
            <section className="mission-system" aria-labelledby="mission-provider" data-testid="configured-model-card">
              <h2 id="mission-provider">{providerState.data ? providerState.status === "live" ? "Configured model · next turn" : "Last confirmed model · stale" : "Model configuration unavailable"}</h2>
              <p title={providerState.data?.active.model}>{providerState.data?.active.model || "Not reported"}</p>
              <span>{providerState.data ? MODES[providerState.data.mode] + " · " + providerState.data.active.provider : "Provider unknown"}</span>
              <span>{feedLabel(providerState)}</span>
              {typeof providerState.data?.last_request.model === "string" && <span>Last model request: {providerState.data.last_request.model}</span>}
              {typeof providerState.data?.last_request.reported_model === "string" && providerState.data.last_request.reported_model !== (providerState.data.last_request.requested_model || providerState.data.last_request.model) && <span>Reported model: {providerState.data.last_request.reported_model}</span>}
            </section>
            {active && <section className="mission-system" aria-labelledby="mission-running-model" data-testid="running-model-card">
              <h2 id="mission-running-model">{connection === "live" ? "Running task model" : "Last observed task model · stale"}</h2>
              <p>{active.model || "Not reported"}</p><span>{active.provider || "Provider not reported"}</span>
            </section>}
            <section className="mission-system" aria-labelledby="mission-desktop" data-testid="desktop-status-card">
              <h2 id="mission-desktop">{connection === "live" ? "Desktop" : "Desktop · last confirmed state is stale"}</h2>
              <p>{snapshot?.desktop === true ? "Connected" : snapshot?.desktop === false ? "Not connected" : "Not reported"}</p>
              <span>Host changes may require review</span>
            </section>
            <section className="mission-system" aria-labelledby="mission-voices">
              <h2 id="mission-voices">{detail.voicesLive ? "Installed voices" : "Installed voices · stale or unavailable"}</h2>
              <p>{detail.voices.length ? detail.voices.map((v) => v.label + (v.id.startsWith("custom_") ? " (custom)" : "")).join(" / ") : "Not reported"}</p>
              <span>{detail.voices.filter((v) => v.loaded).map((v) => v.label + " loaded").join(" · ") || "Voice residency not reported"}</span>
              <details className="mission-studio">
                <summary>Voice Studio CLI</summary>
                <p>From the project root, list local profiles:</p>
                <code>python3 -m engines.tts.voice_studio list</code>
                <p>Import and training require local consent and review. This panel cannot upload samples or replace TTS models.</p>
              </details>
            </section>
            <ProviderSettings />
            <PipelineSettings />
            <ApprovalControls online={connection === "live"} pendingCount={awaitingReview === null ? null : awaitingReview.length} />
          </div>
        </main>
        <footer className="mission-bottom">
          <span>STARLIGHT / LOCAL INTERFACE</span>
          <span>{seen ? "Engine snapshot · " + time(seen) : "Waiting for engine · no simulated activity"}</span>
        </footer>
      </div>
    </div>
  );
}
