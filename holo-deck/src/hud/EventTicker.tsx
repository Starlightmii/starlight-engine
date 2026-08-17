/**
 * EventTicker — last 20 events, timestamp + colored icon per §2.2.
 * Upgraded: row-in animation on new events, signal tiers, tabular timestamps.
 */
import { useEngine } from "../store/useEngine";
import { Panel } from "./primitives";

const ICONS: Record<string, { icon: string; color: string }> = {
  WakeDetected: { icon: "●", color: "var(--primary)" },
  SpeechDetected: { icon: "●", color: "#60a5fa" },
  CommandReady: { icon: "›", color: "#60a5fa" },
  ASRPartial: { icon: "·", color: "var(--text-dim)" },
  ASRCompleted: { icon: "✓", color: "var(--ok)" },
  SpeakerVerified: { icon: "✓", color: "var(--ok)" },
  SpeakerRejected: { icon: "✕", color: "var(--alert)" },
  LLMStarted: { icon: "●", color: "var(--warn)" },
  LLMToken: { icon: "·", color: "var(--text-dim)" },
  LLMFinished: { icon: "✓", color: "var(--ok)" },
  AckPlaying: { icon: "♪", color: "#fbbf24" },
  TTSStarted: { icon: "●", color: "var(--primary)" },
  TTSSentencePlayed: { icon: "●", color: "var(--primary)" },
  TTSFinished: { icon: "✓", color: "var(--ok)" },
  UserInterrupted: { icon: "✕", color: "var(--alert)" },
  ResourceModeChanged: { icon: "!", color: "var(--warn)" },
  EngineLoaded: { icon: "●", color: "var(--ok)" },
  ASRTimeout: { icon: "!", color: "var(--warn)" },
  VoiceLoopComplete: { icon: "✓", color: "var(--ok)" },
  SilenceDetected: { icon: "·", color: "var(--text-dim)" },
  ToggleChanged: { icon: "●", color: "var(--warn)" },
};

// alerts get tier 1; routine flow tier 2; noise tier 3
const TIER: Record<string, string> = {
  SpeakerRejected: "t1",
  UserInterrupted: "t1",
  ASRTimeout: "t1",
  WakeDetected: "t1",
  VoiceLoopComplete: "t1",
};

export default function EventTicker() {
  const events = useEngine((s) => s.events);
  const visible = events
    .filter((e) => !["audio_level", "avatar_state", "_keepalive"].includes(e.event))
    .slice(-20);

  return (
    <Panel
      title="EVENT TICKER"
      style={{ flex: 1, display: "flex", flexDirection: "column", minHeight: 0 }}
      right={<span className="data tabular t3" style={{ fontSize: 8 }}>{visible.length}/20</span>}
    >
      <div style={{ flex: 1, overflowY: "auto", display: "flex", flexDirection: "column-reverse", minHeight: 0 }}>
        <div>
          {visible.map((e, i) => {
            const meta = ICONS[e.event] ?? { icon: "·", color: "var(--text-dim)" };
            const tier = TIER[e.event] ?? "t2";
            const isNewest = i === visible.length - 1;
            const detail = Object.entries(e)
              .filter(([k]) => !["event", "ts", "src"].includes(k))
              .map(([k, v]) => `${k}=${typeof v === "number" ? (k === "score" || k === "confidence" ? Number(v).toFixed(2) : v) : String(v).slice(0, 24)}`)
              .join(" ")
              .slice(0, 48);
            return (
              <div
                key={`${e.ts}-${i}`}
                className={`data ${tier} ${isNewest ? "row-in" : ""}`}
                style={{ fontSize: 9.5, lineHeight: 1.85, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}
              >
                <span className="tabular" style={{ color: "var(--text-faint)" }}>
                  {new Date(e.ts * 1000).toLocaleTimeString("en-GB", { hour12: false })}
                </span>{" "}
                <span style={{ color: meta.color }}>{meta.icon}</span>{" "}
                <span style={{ color: meta.color }}>{e.event}</span>{" "}
                <span className="t3">{detail}</span>
              </div>
            );
          })}
        </div>
      </div>
    </Panel>
  );
}
