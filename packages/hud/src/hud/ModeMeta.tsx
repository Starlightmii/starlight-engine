/**
 * ModeMeta — AUDIT §96/§97/§98: the bottom identity line, standardized.
 *
 * Before: each mode hand-rolled its own footer ("MOONLIGHT · IDLE · DIAMOND
 * PERSONA", "MOONLIGHT · ... · WAVE FIELD") — free-form and inconsistent.
 *
 * Now: one shared block with explicit key/value pairs:
 *
 *     MOONLIGHT
 *     MODE WAVE · STATE IDLE · SCENE WAVE FIELD
 *
 * SCENE reflects the active construct when one is projected, otherwise the
 * mode's home scene (§97).
 */
import type { CSSProperties } from "react";
import { useHolo } from "../store/holo";

const SCENE_HOME: Record<string, string> = {
  holo: "CORE",
  ascii: "DIAMOND",
  wave: "WAVE FIELD",
};

export default function ModeMeta({ pcolor }: { pcolor: string }) {
  const persona = useHolo((s) => s.persona);
  const phase = useHolo((s) => s.phase);
  const online = useHolo((s) => s.online);
  const uiMode = useHolo((s) => s.uiMode);
  const projected = useHolo((s) => s.projected);

  const name = persona === "zero_two" ? "ZERO TWO" : "MOONLIGHT";
  const scene = projected ? projected.id.toUpperCase() : SCENE_HOME[uiMode] ?? "CORE";
  const state = !online ? "OFFLINE" : phase;

  const kv: CSSProperties = { color: "var(--text-dim)" };
  const val: CSSProperties = { color: "var(--text)" };

  return (
    <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 3 }}>
      <div className="mono" style={{ fontSize: 12, color: pcolor, letterSpacing: "0.02em" }}>
        {name}
      </div>
      <div className="mono" style={{ fontSize: 10, letterSpacing: "0.04em", display: "flex", gap: 14 }}>
        <span><span style={kv}>MODE </span><span style={val}>{uiMode.toUpperCase()}</span></span>
        <span><span style={kv}>STATE </span><span style={{ ...val, color: !online ? "var(--alert)" : undefined }}>{state}</span></span>
        <span><span style={kv}>SCENE </span><span style={val}>{scene}</span></span>
      </div>
    </div>
  );
}
