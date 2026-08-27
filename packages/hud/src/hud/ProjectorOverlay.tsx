/**
 * P33 — PROJECTOR OVERLAY v2 (diamond engine).
 *
 * Jarvis-style object projection controls, visible in BOTH holo + ascii modes:
 *   • [P] — open the constructor: type ANY word → built live by the shape
 *           grammar (no stored list), plus quick-pick known nouns
 *   • [T] — toggle ascii style: CIRCLE (live hologram) ↔ PERSONA (anime face)
 *   • [X] — dismiss the current projection early
 *   • [R] — re-construct the current noun with a NEW seed (fresh variant)
 *
 * Auto-summon also happens from speech (objectNouns watcher).
 */
import { useEffect, useRef, useState } from "react";
import { useHolo } from "../store/holo";
import { OBJECT_IDS } from "../ascii/objectNouns";

// tiny glyph per known noun for the quick grid
const GLYPHS: Record<string, string> = {
  car: "🚗", cat: "🐱", dog: "🐶", plane: "✈", building: "🏢", heart: "♥",
  rocket: "🚀", star: "★", moon: "☾", flower: "✿", tree: "🌲", bird: "🐦",
  fish: "🐟", boat: "⛵", robot: "🤖", coffee: "☕", book: "📖", sun: "☀",
  cloud: "☁", butterfly: "🦋", crown: "👑", sword: "⚔", music: "♪", pizza: "🍕",
  diamond: "◆", dragon: "🐉", planet: "🪐", clock: "⏱", castle: "🏰",
};

export default function ProjectorOverlay() {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);
  const projected = useHolo((s) => s.projected);
  const asciiStyle = useHolo((s) => s.asciiStyle);
  const uiMode = useHolo((s) => s.uiMode);
  const persona = useHolo((s) => s.persona);

  const pcolor = persona === "zero_two" ? "var(--zero-two)" : "var(--moonlight)";

  // hotkeys P / T / X / R (never hijack inputs)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      const k = e.key.toLowerCase();
      if (k === "p") setOpen((v) => !v);
      else if (k === "t") {
        useHolo.getState().setAsciiStyle(useHolo.getState().asciiStyle === "circle" ? "persona" : "circle");
      } else if (k === "x") {
        useHolo.getState().clearObject();
      } else if (k === "r") {
        // re-construct current noun with a fresh seed → new variant
        const cur = useHolo.getState().projected;
        if (cur) useHolo.getState().summonObject(cur.id, (Math.random() * 0xffffffff) >>> 0);
      } else if (k === "escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // focus the input when the picker opens
  useEffect(() => {
    if (open) setTimeout(() => inputRef.current?.focus(), 30);
  }, [open]);

  const summon = (noun: string, seed?: number) => {
    const clean = noun.trim().toLowerCase();
    if (!clean) return;
    useHolo.getState().summonObject(clean, seed);
    setOpen(false);
    setQuery("");
  };

  return (
    <>
      {/* AUDIT §26 — persona style + construct are both visual-engine
          functions; group them under one VISUAL label instead of letting
          them float as unrelated buttons. */}
      <div style={{
        position: "absolute", bottom: "calc(var(--input-band-h) + 18px)", right: 18, zIndex: 30,
        display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 4, pointerEvents: "auto",
      }}>
        <span className="mono" style={{ fontSize: 8, letterSpacing: "0.14em", color: "var(--text-dim)", opacity: 0.7 }}>VISUAL</span>
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
        {projected && (
          <>
            <button className="mono" onClick={() => {
              useHolo.getState().summonObject(projected.id, (Math.random() * 0xffffffff) >>> 0);
            }} title="re-construct with a new seed [R]" aria-label="re-construct object with a new seed" style={{
              background: "rgba(13,18,26,0.85)", border: `1px solid ${pcolor}`, color: pcolor,
              padding: "6px 10px", borderRadius: 8, cursor: "pointer", fontSize: 11, letterSpacing: "0.02em",
            }}>
              ↻ {projected.id.toUpperCase()}
            </button>
            <button className="mono" onClick={() => useHolo.getState().clearObject()} title="dismiss projection [X]" aria-label="dismiss projection" style={{
              background: "rgba(13,18,26,0.85)", border: `1px solid ${pcolor}`, color: pcolor,
              padding: "6px 10px", borderRadius: 8, cursor: "pointer", fontSize: 11, letterSpacing: "0.02em",
            }}>
              ✕
            </button>
          </>
        )}
        {uiMode === "ascii" && (
          <button className="mono" onClick={() => useHolo.getState().setAsciiStyle(asciiStyle === "circle" ? "persona" : "circle")} title="toggle ascii style [T]" style={{
            background: "rgba(13,18,26,0.85)", border: `1px solid ${pcolor}`, color: pcolor,
            padding: "6px 10px", borderRadius: 8, cursor: "pointer", fontSize: 11, letterSpacing: "0.02em",
          }}>
            {asciiStyle === "circle" ? "◉ CIRCLE" : "☺ PERSONA"}
          </button>
        )}
        <button className="mono" onClick={() => setOpen((v) => !v)} title="object constructor [P]" aria-label="object constructor" aria-expanded={open} style={{
          background: open ? pcolor : "rgba(13,18,26,0.85)",
          border: `1px solid ${pcolor}`, color: open ? "#05070A" : pcolor,
          padding: "6px 12px", borderRadius: 8, cursor: "pointer", fontSize: 12, letterSpacing: "0.03em",
          boxShadow: open ? `0 2px 12px ${pcolor}33` : "none",
        }}>
          ◈ CONSTRUCT
        </button>
        </div>
      </div>

      {/* constructor panel */}
      {open && (
        <div style={{
          position: "absolute", bottom: "calc(var(--input-band-h) + 64px)", right: 18, zIndex: 31,
          width: 340, maxHeight: 400, overflowY: "auto",
          background: "rgba(13,18,26,0.92)", border: `1px solid ${pcolor}`,
          borderRadius: 12, padding: 12, pointerEvents: "auto",
          boxShadow: `0 4px 24px rgba(0,0,0,0.6), inset 0 0 0 1px var(--border-subtle)`,
        }}>
          <div className="head-font" style={{ fontSize: 13, fontWeight: 550, letterSpacing: "-0.01em", color: pcolor, marginBottom: 10 }}>
            ◈ LIVE CONSTRUCTOR · ANY WORD
          </div>

          {/* free-text: type anything, it's built in real time */}
          <form onSubmit={(e) => { e.preventDefault(); summon(query); }} style={{ display: "flex", gap: 6, marginBottom: 10 }}>
            <input
              ref={inputRef}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="type anything — dragon, guitar, satellite…"
              className="mono"
              style={{
                flex: 1, background: "var(--surface-2)", border: "1px solid var(--border-standard)",
                color: "var(--text)", borderRadius: 8, padding: "8px 10px", fontSize: 12, outline: "none",
              }}
            />
            <button type="submit" className="mono" style={{
              background: pcolor, color: "#05070A", border: "none", borderRadius: 8,
              padding: "8px 12px", fontSize: 11, letterSpacing: "0.02em", cursor: "pointer",
            }}>
              BUILD
            </button>
          </form>

          {/* quick-pick known nouns */}
          <div style={{ display: "grid", gridTemplateColumns: "repeat(5, 1fr)", gap: 5 }}>
            {OBJECT_IDS.map((id) => (
              <button key={id} onClick={() => summon(id)} title={id} style={{
                background: projected?.id === id ? pcolor : "var(--surface-2)",
                border: `1px solid ${projected?.id === id ? pcolor : "rgba(255,255,255,0.12)"}`,
                color: projected?.id === id ? "#05070A" : "var(--text)",
                borderRadius: 8, padding: "6px 2px", cursor: "pointer",
                display: "flex", flexDirection: "column", alignItems: "center", gap: 2,
              }}>
                <span style={{ fontSize: 16 }}>{GLYPHS[id] ?? "◈"}</span>
                <span className="mono" style={{ fontSize: 8, letterSpacing: "0.03em" }}>{id.toUpperCase()}</span>
              </button>
            ))}
          </div>
          <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)", marginTop: 10, lineHeight: 1.5 }}>
            every object is <b>constructed live</b> from the shape grammar — not stored.
            <br />[P] constructor · [R] new variant · [T] ascii style · [X] dismiss
          </div>
        </div>
      )}
    </>
  );
}
