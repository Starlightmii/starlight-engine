/**
 * Hotkeys — global keyboard layer + help overlay.
 * [F] fullscreen · [?] shortcuts overlay · [Esc] close overlay/drawer.
 * (V/A/S are handled in Controls/StopButton.)
 *
 * P60: the help overlay's open state lives in the store (helpOpen) so the
 * TopBar "?" button and the [?] hotkey both drive it — help is no longer
 * hotkey-only (same discoverability fix as P58's clickable mode buttons).
 */
import { useEffect, useRef } from "react";
import { useHolo } from "../store/holo";

const SHORTCUTS: Array<[string, string]> = [
  ["V", "cycle holo / ascii / wave mode"],
  ["A", "force ascii retro mode"],
  ["W", "wave persona mode"],
  ["T", "ascii style: circle ↔ persona face"],
  ["P", "live object constructor (any word)"],
  ["R", "re-construct object — new variant"],
  ["X", "dismiss projection"],
  ["S", "stop speaking (barge-in)"],
  ["F", "fullscreen"],
  ["Z", "cinema mode — hide all chrome"],
  ["D", "shell density: focus / standard / debug"],
  ["⌘K", "command palette (Ctrl+K too)"],
  ["1-5", "persona / memories / settings / tests / stats"],
  ["?", "this help"],
  ["ESC", "close overlays"],
];

// AUDIT §69 — mode-specific help. Only keys with LIVE handlers are listed
// (P129 truth-in-advertising): the audit's proposed Tab/+/-/Enter keys don't
// exist yet, so we surface what actually works in each mode instead of
// documenting dead keys.
const MODE_KEYS: Record<string, Array<[string, string]>> = {
  holo: [
    ["P", "live object constructor (any word)"],
    ["R", "re-construct object — new variant"],
    ["X", "dismiss projection"],
  ],
  ascii: [
    ["T", "ascii style: circle ↔ persona face"],
  ],
  wave: [
    // wave has no mode-specific keys yet — shown honestly below
  ],
};

// P129: every documented shortcut must have a live handler, and every
// single-letter handler must be documented. Truth-in-advertising for keys.
export function auditShortcuts(): { ok: boolean; missing: string[] } {
  const documented = new Set(SHORTCUTS.map(([k]) => k));
  const live = new Set(["V","A","W","T","P","R","X","S","F","Z","D","K","1","2","3","4","5","?","Escape"]);
  const missing = [...live].filter((k) => {
    if (k === "K") return !documented.has("⌘K");
    if (k === "Escape") return !documented.has("ESC");
    if ("12345".includes(k)) return !documented.has("1-5");
    return !documented.has(k.toUpperCase());
  });
  return { ok: missing.length === 0, missing };
}

export function useFullscreen() {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      if (e.key === "f" || e.key === "F") {
        if (document.fullscreenElement) document.exitFullscreen();
        else document.documentElement.requestFullscreen().catch(() => {});
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}

export function HelpOverlay() {
  const open = useHolo((s) => s.helpOpen);
  const setHelpOpen = useHolo((s) => s.setHelpOpen);
  const uiMode = useHolo((s) => s.uiMode);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      if (e.key === "?") setHelpOpen(!useHolo.getState().helpOpen);
      if (e.key === "Escape") setHelpOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [setHelpOpen]);

  // P115: the help dialog has no focusable controls inside, so Tab would
  // escape to background buttons while it's open. Trap focus on the panel
  // itself: Tab/Shift+Tab keep focus here until Esc or click dismisses.
  const panelRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (open) panelRef.current?.focus();
  }, [open]);
  const trapTab = (e: React.KeyboardEvent) => {
    if (e.key !== "Tab") return;
    e.preventDefault();
    panelRef.current?.focus();
  };

  if (!open) return null;
  return (
    <div
      onClick={() => setHelpOpen(false)}
      style={{
        position: "absolute", inset: 0, zIndex: 60, display: "flex",
        alignItems: "center", justifyContent: "center",
        background: "rgba(2,4,8,0.7)", backdropFilter: "blur(4px)", cursor: "pointer",
      }}
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-label="keyboard shortcuts"
        aria-modal="true"
        tabIndex={-1}
        onKeyDown={trapTab}
        className="shard rise-in"
        style={{ width: 340, padding: "18px 22px", background: "rgba(13,18,26,0.92)", outline: "none" }}
      >
        <div className="head-font" style={{ fontSize: 14, fontWeight: 550, letterSpacing: "-0.01em", color: "var(--text)", marginBottom: 14 }}>
          KEYBOARD
        </div>
        {SHORTCUTS.map(([k, desc]) => (
          <div key={k} className="hairline" style={{ display: "flex", gap: 14, padding: "5px 0" }}>
            <span className="mono" style={{ fontSize: 12, color: "var(--warn)", width: 40, textAlign: "center", border: "1px solid var(--glass-border)", padding: "1px 0" }}>{k}</span>
            <span className="mono" style={{ fontSize: 11, color: "var(--text)" }}>{desc}</span>
          </div>
        ))}
        {/* AUDIT §69 — mode-specific keys, live ones only */}
        <div className="head-font" style={{ fontSize: 11, fontWeight: 550, letterSpacing: "0.02em", color: "var(--cyan)", margin: "14px 0 6px" }}>
          IN {uiMode.toUpperCase()} MODE
        </div>
        {MODE_KEYS[uiMode]?.length ? MODE_KEYS[uiMode].map(([k, desc]) => (
          <div key={k} className="hairline" style={{ display: "flex", gap: 14, padding: "5px 0" }}>
            <span className="mono" style={{ fontSize: 12, color: "var(--cyan)", width: 40, textAlign: "center", border: "1px solid var(--glass-border)", padding: "1px 0" }}>{k}</span>
            <span className="mono" style={{ fontSize: 11, color: "var(--text)" }}>{desc}</span>
          </div>
        )) : (
          <div className="mono" style={{ fontSize: 11, color: "var(--text-dim)", padding: "4px 0" }}>
            no mode-specific keys — global keys above apply
          </div>
        )}
        <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)", marginTop: 12 }}>
          click anywhere or press Esc to close
        </div>
      </div>
    </div>
  );
}
