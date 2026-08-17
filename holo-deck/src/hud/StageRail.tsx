/**
 * StageRail — persistent pipeline anchor (FUI lesson: Iron Man HUD keeps 5
 * persistent status icons). Shows where the current turn is:
 * WAKE → ASR → VERIFY → LLM → TTS. Active stage glows persona color.
 * Motion: 240ms ease-in-out state transitions (Material standard).
 */
import { useEngine } from "../store/useEngine";

type StageId = "wake" | "asr" | "verify" | "llm" | "tts";

const STAGES: { id: StageId; label: string }[] = [
  { id: "wake", label: "WAKE" },
  { id: "asr", label: "ASR" },
  { id: "verify", label: "VERIFY" },
  { id: "llm", label: "LLM" },
  { id: "tts", label: "TTS" },
];

export default function StageRail() {
  const mode = useEngine((s) => s.mode);
  const t = useEngine((s) => s.transcript);
  const wake = useEngine((s) => s.wake);

  const now = Date.now() / 1000;
  const wakeRecent = wake.fired != null && now - wake.firedTs < 2.5;

  // derive stage states from existing store fields (no engine changes)
  const active: Record<StageId, boolean> = {
    wake: wakeRecent,
    asr: mode === "listening" && t.turnActive,
    verify: false, // verify is instantaneous — shown as done when score present
    llm: mode === "thinking" || (t.turnActive && !!t.llmStream && mode !== "talking"),
    tts: mode === "talking",
  };
  const done: Record<StageId, boolean> = {
    wake: t.turnActive || wakeRecent,
    asr: !!t.asrFinal || mode === "thinking" || mode === "talking",
    verify: t.verifyScore != null,
    llm: mode === "talking" || (!!t.llmStream && mode !== "thinking" && mode !== "listening"),
    tts: false,
  };

  const anyActive = Object.values(active).some(Boolean);

  return (
    <div
      style={{
        position: "absolute",
        top: 14,
        left: "50%",
        transform: "translateX(-50%)",
        zIndex: 12,
        display: "flex",
        alignItems: "center",
        gap: 0,
        padding: "8px 20px",
        background: "rgba(14, 17, 26, 0.55)",
        border: "1px solid var(--panel-border)",
        borderRadius: 999,
        backdropFilter: "blur(14px)",
        boxShadow: "0 8px 24px rgba(0,0,0,0.35)",
        opacity: anyActive || t.turnActive ? 1 : 0.6,
        transition: "opacity 240ms ease-in-out",
        pointerEvents: "none",
      }}
    >
      {STAGES.map((s, i) => {
        const isActive = active[s.id];
        const isDone = done[s.id] && !isActive;
        const color = isActive
          ? "var(--primary)"
          : isDone
            ? "var(--ok)"
            : "var(--text-faint)";
        return (
          <div key={s.id} style={{ display: "flex", alignItems: "center" }}>
            {i > 0 && (
              <div
                style={{
                  width: 24,
                  height: 1.5,
                  margin: "0 8px",
                  borderRadius: 999,
                  background: isDone || isActive
                    ? "color-mix(in srgb, var(--primary) 55%, transparent)"
                    : "rgba(255,255,255,0.1)",
                  transition: "background 240ms ease-in-out",
                }}
              />
            )}
            <div
              style={{
                display: "flex",
                flexDirection: "column",
                alignItems: "center",
                gap: 3,
                minWidth: 46,
              }}
            >
              <span
                className={isActive ? "mode-pulse" : undefined}
                style={{
                  width: 8,
                  height: 8,
                  borderRadius: "50%",
                  background: isActive || isDone ? color : "transparent",
                  border: `1.5px solid ${color}`,
                  transition: "all 240ms ease-in-out",
                }}
              />
              <span
                className="mlabel"
                style={{
                  fontSize: 8,
                  fontWeight: isActive ? 700 : 600,
                  color,
                  letterSpacing: "0.14em",
                  transition: "color 240ms ease-in-out",
                }}
              >
                {s.label}
              </span>
            </div>
          </div>
        );
      })}
    </div>
  );
}
