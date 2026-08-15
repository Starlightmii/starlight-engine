/**
 * StageRail — persistent pipeline anchor (FUI lesson: Iron Man HUD keeps 5
 * persistent status icons). Shows where the current turn is:
 * WAKE → ASR → VERIFY → LLM → TTS. Active stage glows persona color.
 * Motion: 240ms ease-in-out state transitions (Material standard).
 */
import { useEngine } from "../store/useEngine";

type StageId = "wake" | "asr" | "verify" | "llm" | "tts";

const STAGES: { id: StageId; icon: string; label: string }[] = [
  { id: "wake", icon: "◉", label: "WAKE" },
  { id: "asr", icon: "≋", label: "ASR" },
  { id: "verify", icon: "⬡", label: "VERIFY" },
  { id: "llm", icon: "◈", label: "LLM" },
  { id: "tts", icon: "◢", label: "TTS" },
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
        padding: "6px 18px",
        background: "rgba(8, 12, 22, 0.55)",
        border: "1px solid var(--panel-border)",
        clipPath:
          "polygon(12px 0, calc(100% - 12px) 0, 100% 50%, calc(100% - 12px) 100%, 12px 100%, 0 50%)",
        backdropFilter: "blur(6px)",
        opacity: anyActive || t.turnActive ? 1 : 0.55,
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
                  width: 26,
                  height: 1,
                  margin: "0 6px",
                  background: isDone || isActive
                    ? "color-mix(in srgb, var(--primary) 55%, transparent)"
                    : "rgba(255,255,255,0.12)",
                  transition: "background 240ms ease-in-out",
                }}
              />
            )}
            <div
              style={{
                display: "flex",
                flexDirection: "column",
                alignItems: "center",
                gap: 2,
                minWidth: 44,
              }}
            >
              <span
                className={isActive ? "mode-pulse" : undefined}
                style={{
                  fontSize: 13,
                  color,
                  textShadow: isActive
                    ? "0 0 10px color-mix(in srgb, var(--primary) 80%, transparent)"
                    : "none",
                  transition: "color 240ms ease-in-out",
                }}
              >
                {isDone ? "✓" : s.icon}
              </span>
              <span
                className="mlabel"
                style={{
                  fontSize: 7,
                  color,
                  letterSpacing: "0.18em",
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
