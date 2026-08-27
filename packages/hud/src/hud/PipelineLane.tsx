/**
 * PipelineLane — BLUEPRINT #8 (AUDIT §34).
 * "The shell does not show the pipeline" — the biggest missing functional
 * visualization. One compact status line:
 *
 *     MIC → WAKE → VERIFY → ASR → LLM → TTS → SPEAK
 *
 * The active stage illuminates (persona color + glow); stages already passed
 * this turn stay faintly lit so you can see how far through the loop she is.
 * Idle → everything dim. Driven by store.pipelineStage (set from engine events).
 */
import { useEffect, useState } from "react";
import { useHolo, PIPELINE_ORDER } from "../store/holo";
import type { PipelineStage } from "../store/holo";

const LABEL: Record<PipelineStage, string> = {
  idle: "·",
  mic: "MIC",
  wake: "WAKE",
  verify: "VERIFY",
  asr: "ASR",
  llm: "LLM",
  tts: "TTS",
  speak: "SPEAK",
};

export default function PipelineLane() {
  const stage = useHolo((s) => s.pipelineStage);
  const stageTs = useHolo((s) => s.pipelineTs);
  const persona = useHolo((s) => s.persona);
  const online = useHolo((s) => s.online);
  const [now, setNow] = useState(Date.now() / 1000);

  useEffect(() => {
    const t = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(t);
  }, []);

  const accent = persona === "zero_two" ? "var(--zero-two)" : "var(--moonlight)";
  const activeIdx = stage === "idle" ? -1 : PIPELINE_ORDER.indexOf(stage);
  // stale stage (>6s with no new event) → treat as dimming back toward idle
  const stale = stage !== "idle" && now - stageTs > 6;

  return (
    <div
      className="pipeline-lane"
      role="status"
      aria-label={`voice pipeline stage: ${stage}`}
      style={{
        display: "flex",
        alignItems: "center",
        gap: 6,
        padding: "5px 12px",
        borderRadius: 999,
        background: "var(--glass)",
        border: "1px solid var(--border)",
        backdropFilter: "blur(10px)",
        WebkitBackdropFilter: "blur(10px)",
        opacity: online ? 1 : 0.45,
        transition: "opacity 0.4s",
        userSelect: "none",
      }}
    >
      {PIPELINE_ORDER.map((st, i) => {
        const isActive = i === activeIdx && !stale;
        const isPast = activeIdx >= 0 && i < activeIdx && !stale;
        const color = isActive
          ? accent
          : isPast
            ? "var(--muted-foreground)"
            : "var(--muted-foreground)";
        return (
          <span key={st} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            <span
              style={{
                fontSize: 10,
                letterSpacing: "0.08em",
                fontWeight: isActive ? 700 : 500,
                color,
                opacity: isActive ? 1 : isPast ? 0.75 : 0.35,
                textShadow: isActive ? `0 0 8px ${accent}` : "none",
                transition: "opacity 0.25s, color 0.25s, text-shadow 0.25s",
              }}
            >
              {LABEL[st]}
            </span>
            {i < PIPELINE_ORDER.length - 1 && (
              <span
                aria-hidden
                style={{
                  fontSize: 9,
                  color: "var(--muted-foreground)",
                  opacity: isPast || isActive ? 0.8 : 0.25,
                  transition: "opacity 0.25s",
                }}
              >
                →
              </span>
            )}
          </span>
        );
      })}
    </div>
  );
}
