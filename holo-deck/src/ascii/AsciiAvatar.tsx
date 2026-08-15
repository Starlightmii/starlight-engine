/**
 * AsciiAvatar — zero-GPU retro avatar (§6). <pre> face driven by avatar_state,
 * mini vitals + last transcript under the face.
 */
import { useMemo } from "react";
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";
import { renderFace } from "./frames";

export default function AsciiAvatar() {
  const avatar = useEngine((s) => s.avatar);
  const persona = useEngine((s) => s.persona);
  const resources = useEngine((s) => s.resources);
  const transcript = useEngine((s) => s.transcript);
  const wake = useEngine((s) => s.wake);
  const tok = PERSONA_TOKENS[persona];

  const face = useMemo(
    () => renderFace(persona, { mouth: avatar.mouth, blink: avatar.blink, emotion: avatar.emotion }),
    // re-render at ~10Hz max via mouth/blink changes
    [persona, avatar.mouth, avatar.blink, avatar.emotion]
  );

  const gpu = resources?.gpu;
  const lastLine = transcript.asrFinal || transcript.asrPartial || "…";

  return (
    <div
      style={{
        position: "absolute",
        inset: 0,
        display: "grid",
        placeItems: "center",
        background: "#05070d",
        zIndex: 5,
      }}
    >
      <div style={{ textAlign: "center" }}>
        <div className="mlabel" style={{ color: tok.primary, marginBottom: 8, letterSpacing: "0.3em" }}>
          ▸ RETRO MODE — GPU CONSERVED
        </div>
        <pre
          style={{
            fontFamily: "var(--font-mono)",
            fontSize: 14,
            lineHeight: 1.15,
            color: tok.primary,
            textShadow: `0 0 10px ${tok.primary}66`,
            margin: 0,
            textAlign: "left",
            display: "inline-block",
          }}
        >
          {face.join("\n")}
        </pre>
        <div
          className="data"
          style={{ marginTop: 12, fontSize: 10, color: "var(--text-dim)", letterSpacing: "0.1em" }}
        >
          GPU {gpu?.util ?? "--"}% · {gpu?.vram_used_mb ?? "--"}MB · MODE {avatar.mode.toUpperCase()} ·
          WAKE m={wake.scores.moonlight?.toFixed(2)} z={wake.scores.zero_two?.toFixed(2)}
        </div>
        <div
          className="data"
          style={{
            marginTop: 6,
            fontSize: 12,
            color: "var(--text)",
            maxWidth: 480,
            overflow: "hidden",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
          }}
        >
          ❝ {lastLine} ❞
        </div>
      </div>
    </div>
  );
}
