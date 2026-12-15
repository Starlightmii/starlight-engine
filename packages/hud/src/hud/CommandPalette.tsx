/**
 * CommandPalette — ⌘K / Ctrl+K quick-action launcher (Linear/Vercel/Raycast
 * pattern). Fuzzy-ish filter over every action: persona switch, mode toggle,
 * drawers, stop, fullscreen, simulate. Keyboard-first: ↑↓ navigate, Enter run,
 * Esc close. All actions reuse the exact same handlers the drawers use.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { useHolo } from "../store/holo";
import { sendWs } from "../net/ws";
import { resetLayout } from "./PanelFrame";
import { savePersona, type VoicePersona } from "../providerFeed";

export interface Command {
  id: string;
  label: string;
  hint?: string;
  section: string;
  run: () => void;
}

export default function CommandPalette({
  open,
  onClose,
  openDrawer,
  openConvo,
}: {
  open: boolean;
  onClose: () => void;
  openDrawer: (d: "settings" | "persona" | "memories" | "tests") => void;
  openConvo: () => void;
}) {
  const [query, setQuery] = useState("");
  const [sel, setSel] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const wsConnected = useHolo((s) => s.wsConnected);
  const uiMode = useHolo((s) => s.uiMode);
  const persona = useHolo((s) => s.persona);
  const zen = useHolo((s) => s.zen);
  const shellDensity = useHolo((s) => s.shellDensity);

  const commands = useMemo<Command[]>(() => {
    const toast = useHolo.getState().pushToast;
    const changePersona = (value: VoicePersona) => {
      void savePersona(value).then(result => toast(result.message, result.ok ? "ok" : "warn"));
    };
    const list: Command[] = [
      // persona
      {
        id: "persona-moonlight", label: "Switch persona → MOONLIGHT", hint: "green · saved voice persona", section: "PERSONA",
        run: () => changePersona("moonlight"),
      },
      {
        id: "persona-zero_two", label: "Switch persona → ZERO TWO", hint: "red · saved voice persona", section: "PERSONA",
        run: () => changePersona("zero_two"),
      },
      // view
      {
        id: "mode-toggle",
        label: uiMode === "holo" ? "Switch to ASCII mode" : uiMode === "ascii" ? "Switch to WAVE persona mode" : "Switch to HOLO 3D mode",
        hint: "V", section: "VIEW",
        run: () => { useHolo.getState().setUiMode(uiMode === "holo" ? "ascii" : uiMode === "ascii" ? "wave" : "holo"); useHolo.setState({ autoAscii: false }); },
      },
      {
        id: "mode-wave", label: uiMode === "wave" ? "Leave WAVE persona mode" : "Wave persona mode — living filaments", hint: "W", section: "VIEW",
        run: () => { useHolo.getState().setUiMode(uiMode === "wave" ? "holo" : "wave"); useHolo.setState({ autoAscii: false }); },
      },
      {
        id: "fullscreen", label: "Toggle fullscreen", hint: "F", section: "VIEW",
        run: () => {
          if (document.fullscreenElement) document.exitFullscreen();
          else document.documentElement.requestFullscreen().catch(() => {});
        },
      },
      {
        id: "zen", label: zen ? "Exit cinema mode" : "Cinema mode — hide all chrome", hint: "Z", section: "VIEW",
        run: () => useHolo.setState({ zen: !useHolo.getState().zen }),
      },
      // AUDIT §03 — shell density (panel hierarchy)
      {
        id: "density-focus", label: shellDensity === "focus" ? "Shell density: FOCUS (active)" : "Shell density → FOCUS — always-visible panels only", hint: "D", section: "VIEW",
        run: () => { useHolo.getState().setShellDensity("focus"); toast("shell → FOCUS", "info"); },
      },
      {
        id: "density-standard", label: shellDensity === "standard" ? "Shell density: STANDARD (active)" : "Shell density → STANDARD — + contextual panels", hint: "D", section: "VIEW",
        run: () => { useHolo.getState().setShellDensity("standard"); toast("shell → STANDARD", "info"); },
      },
      {
        id: "density-debug", label: shellDensity === "debug" ? "Shell density: DEBUG (active)" : "Shell density → DEBUG — + phase lane, flight recorder", hint: "D", section: "VIEW",
        run: () => { useHolo.getState().setShellDensity("debug"); toast("shell → DEBUG", "warn"); },
      },
      // drawers
      { id: "drawer-persona", label: "Open PERSONA drawer", hint: "1", section: "PANELS", run: () => openDrawer("persona") },
      { id: "drawer-memories", label: "Open MEMORIES drawer", hint: "2", section: "PANELS", run: () => openDrawer("memories") },
      { id: "drawer-settings", label: "Open SETTINGS drawer", hint: "3", section: "PANELS", run: () => openDrawer("settings") },
      { id: "drawer-tests", label: "Open TESTS drawer", hint: "4", section: "PANELS", run: () => openDrawer("tests") },
      { id: "convo", label: "Toggle CONVERSATION history", hint: "💬", section: "PANELS", run: () => openConvo() },
      {
        id: "reset-layout", label: "Reset panel layout (un-move, un-hide all)", hint: "⟲", section: "PANELS",
        run: () => { resetLayout(); toast("panel layout reset", "info"); },
      },
      // P32 — object projector
      {
        id: "ascii-style", label: "Toggle ASCII style: CIRCLE ↔ PERSONA face", hint: "T", section: "VIEW",
        run: () => {
          const s = useHolo.getState();
          s.setAsciiStyle(s.asciiStyle === "circle" ? "persona" : "circle");
          toast(`ascii style → ${s.asciiStyle === "circle" ? "persona" : "circle"}`, "ok");
        },
      },
      {
        id: "project-heart", label: "Construct ♥ HEART", hint: "P", section: "PROJECTOR",
        run: () => { useHolo.getState().summonObject("heart"); toast("constructing ♥ heart", "ok"); },
      },
      {
        id: "project-car", label: "Construct 🚗 CAR", hint: "P", section: "PROJECTOR",
        run: () => { useHolo.getState().summonObject("car"); toast("constructing 🚗 car", "ok"); },
      },
      {
        id: "project-cat", label: "Construct 🐱 CAT", hint: "P", section: "PROJECTOR",
        run: () => { useHolo.getState().summonObject("cat"); toast("constructing 🐱 cat", "ok"); },
      },
      {
        id: "project-variant", label: "Re-construct current object (new variant)", hint: "R", section: "PROJECTOR",
        run: () => {
          const cur = useHolo.getState().projected;
          if (cur) {
            useHolo.getState().summonObject(cur.id, (Math.random() * 0xffffffff) >>> 0);
            toast(`re-constructing ${cur.id} — new seed`, "ok");
          } else toast("nothing projected yet", "info");
        },
      },
      {
        id: "project-clear", label: "Dismiss current projection", hint: "X", section: "PROJECTOR",
        run: () => { useHolo.getState().clearObject(); toast("projection dismissed", "info"); },
      },
      // actions
      {
        id: "stop", label: "Stop speaking (barge-in)", hint: "S", section: "ACTIONS",
        run: () => { sendWs({ type: "stop_tts" }); toast("stop_tts sent", "warn"); },
      },
      {
        id: "wake-moon", label: "Test: synthetic wake → MOONLIGHT", hint: "WS", section: "ACTIONS",
        run: () => { sendWs({ type: "synthetic_wake", persona: "moonlight" }); toast("synthetic wake → moonlight", "info"); },
      },
      {
        id: "wake-zt", label: "Test: synthetic wake → ZERO TWO", hint: "WS", section: "ACTIONS",
        run: () => { sendWs({ type: "synthetic_wake", persona: "zero_two" }); toast("synthetic wake → zero_two", "info"); },
      },
    ];
    return list;
  }, [uiMode, zen, shellDensity, openDrawer, openConvo]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return commands;
    return commands.filter((c) => (c.label + " " + c.section + " " + (c.hint ?? "")).toLowerCase().includes(q));
  }, [commands, query]);

  // reset on open
  useEffect(() => {
    if (open) {
      setQuery("");
      setSel(0);
      setTimeout(() => inputRef.current?.focus(), 10);
    }
  }, [open]);

  useEffect(() => { setSel(0); }, [query]);

  if (!open) return null;

  const runSel = (c: Command | undefined) => {
    if (!c) return;
    c.run();
    onClose();
  };

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown") { e.preventDefault(); setSel((s) => Math.min(filtered.length - 1, s + 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setSel((s) => Math.max(0, s - 1)); }
    else if (e.key === "Enter") { e.preventDefault(); runSel(filtered[sel]); }
    else if (e.key === "Escape") { e.preventDefault(); onClose(); }
  };

  // group by section preserving order
  const sections: Array<[string, Command[]]> = [];
  for (const c of filtered) {
    const last = sections[sections.length - 1];
    if (last && last[0] === c.section) last[1].push(c);
    else sections.push([c.section, [c]]);
  }

  let idx = -1;

  return (
    <div
      onClick={onClose}
      style={{
        position: "fixed", inset: 0, zIndex: 90, display: "flex",
        alignItems: "flex-start", justifyContent: "center", paddingTop: "14vh",
        background: "rgba(2,4,8,0.6)", backdropFilter: "blur(4px)",
      }}
    >
      <div
        role="dialog"
        aria-label="command palette"
        aria-modal="true"
        onClick={(e) => e.stopPropagation()}
        className="shard rise-in"
        style={{ width: 520, maxHeight: "60vh", display: "flex", flexDirection: "column", background: "rgba(13,18,26,0.92)", borderRadius: 12 }}
      >
        <input
          ref={inputRef}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={onKey}
          placeholder="type a command…  (persona, ascii, stop, memories…)"
          aria-label="command palette"
          role="combobox"
          aria-expanded="true"
          aria-controls="palette-listbox"
          className="mono"
          style={{
            width: "100%", background: "transparent", border: "none", outline: "none",
            color: "var(--text)", fontSize: 15, padding: "12px 14px", letterSpacing: "0.04em",
            borderBottom: "1px solid var(--glass-border)",
          }}
        />
        <div id="palette-listbox" role="listbox" aria-label="commands" style={{ overflowY: "auto", padding: "6px 0" }}>
          {filtered.length === 0 && (
            <div className="mono" style={{ padding: "14px", color: "var(--text-dim)", fontSize: 12 }}>no matching command</div>
          )}
          {sections.map(([sec, cmds]) => (
            <div key={sec}>
              <div className="micro-label" style={{ padding: "8px 14px 4px" }}>{sec}</div>
              {cmds.map((c) => {
                idx++;
                const myIdx = idx; // capture — closures below must not see the loop's final idx
                const active = myIdx === sel;
                return (
                  <div
                    key={c.id}
                    role="option"
                    aria-selected={active}
                    tabIndex={-1}
                    onMouseEnter={() => setSel(myIdx)}
                    onClick={() => runSel(c)}
                    className="mono"
                    style={{
                      display: "flex", justifyContent: "space-between", alignItems: "center",
                      padding: "8px 14px", cursor: "pointer", fontSize: 13,
                      color: active ? "var(--text)" : "var(--text-dim)",
                      background: active ? "var(--surface-3)" : "transparent",
                      borderLeft: active ? "2px solid var(--cyan)" : "2px solid transparent",
                      transition: "background-color 0.1s ease, color 0.1s ease",
                    }}
                  >
                    <span>{c.label}</span>
                    <span style={{ fontSize: 10, color: "var(--text-dim)" }}>{c.hint ?? ""}</span>
                  </div>
                );
              })}
            </div>
          ))}
        </div>
        <div className="mono" style={{ fontSize: 10, color: "var(--text-dim)", padding: "8px 14px", borderTop: "1px solid var(--glass-border)", display: "flex", gap: 14 }}>
          <span>↑↓ navigate</span><span>↵ run</span><span>esc close</span>
          <span style={{ marginLeft: "auto", color: wsConnected ? "var(--ok)" : "var(--alert)" }}>
            WS {wsConnected ? "●" : "○"}
          </span>
          <span style={{ color: "var(--text-dim)" }}>{persona.toUpperCase()}</span>
        </div>
      </div>
    </div>
  );
}
