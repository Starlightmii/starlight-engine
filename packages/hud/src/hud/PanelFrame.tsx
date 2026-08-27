/**
 * PanelFrame — every HUD panel becomes moveable, hideable, resizable.
 *
 * User: "i can't move them or hide them or increase size or decrease...
 * make this possible"
 *
 * - drag the hover grip (⠿) → panel detaches and follows the pointer
 *   (becomes position:fixed wherever you drop it)
 * - drag the corner (◢)     → resize (width + max-height, content scrolls)
 * - click ✕                 → hide; it moves to the RESTORE TRAY (bottom-left)
 * - double-click the grip   → snap back to default flow position
 * - layout persists in localStorage (holodeck.layout.v1)
 *
 * Panels that were never touched stay in the original flow layout — zero
 * visual change until the user grabs one.
 */
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useHolo } from "../store/holo";

export interface PanelLayout {
  x?: number;
  y?: number;
  w?: number;
  h?: number;
  hidden?: boolean;
}
type LayoutMap = Record<string, PanelLayout>;

const KEY = "***";

// ─── tiny external store (no zustand dep, persists on every change) ────────
let layouts: LayoutMap = {};
try {
  const raw = localStorage.getItem(KEY);
  if (raw) {
    const p = JSON.parse(raw) as LayoutMap;
    if (p && typeof p === "object") layouts = p;
  }
} catch { /* corrupt layout — start fresh */ }

const listeners = new Set<() => void>();
function save() {
  try { localStorage.setItem(KEY, JSON.stringify(layouts)); } catch { /* full */ }
}
function setLayout(id: string, patch: Partial<PanelLayout>) {
  layouts = { ...layouts, [id]: { ...(layouts[id] ?? {}), ...patch } };
  save();
  listeners.forEach((l) => l());
}
export function resetLayout() {
  layouts = {};
  save();
  listeners.forEach((l) => l());
}
export function resetLayoutKeepHidden() {
  const kept: LayoutMap = {};
  for (const [id, l] of Object.entries(layouts)) if (l.hidden) kept[id] = { hidden: true };
  layouts = kept;
  save();
  listeners.forEach((l) => l());
}
function subscribe(cb: () => void) {
  listeners.add(cb);
  return () => { listeners.delete(cb); };
}
function useLayout(id: string): PanelLayout {
  const all = useSyncExternalStore(subscribe, () => layouts);
  return all[id] ?? {};
}
function useAllLayouts(): LayoutMap {
  return useSyncExternalStore(subscribe, () => layouts);
}

// ─── PanelFrame ─────────────────────────────────────────────────────────────
export function PanelFrame({ id, title, children }: { id: string; title: string; children: React.ReactNode }) {
  const lay = useLayout(id);
  const zen = useHolo((s) => s.zen);
  const frameRef = useRef<HTMLDivElement>(null);
  const [dragging, setDragging] = useState(false);

  // drag-to-move: detach into fixed position following the pointer
  const onGripDown = (e: React.PointerEvent) => {
    e.preventDefault();
    const el = frameRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const offX = e.clientX - rect.left;
    const offY = e.clientY - rect.top;
    const w = lay.w ?? Math.round(rect.width);
    setDragging(true);
    (e.target as HTMLElement).setPointerCapture(e.pointerId);
    const move = (ev: PointerEvent) => {
      const x = Math.max(0, Math.min(window.innerWidth - 60, ev.clientX - offX));
      const y = Math.max(0, Math.min(window.innerHeight - 30, ev.clientY - offY));
      setLayout(id, { x, y, w });
    };
    const up = () => {
      setDragging(false);
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  // resize from the corner handle
  const onResizeDown = (e: React.PointerEvent) => {
    e.preventDefault();
    e.stopPropagation();
    const el = frameRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const startX = e.clientX, startY = e.clientY;
    const startW = rect.width, startH = rect.height;
    (e.target as HTMLElement).setPointerCapture(e.pointerId);
    const move = (ev: PointerEvent) => {
      const w = Math.max(170, Math.round(startW + (ev.clientX - startX)));
      const h = Math.max(60, Math.round(startH + (ev.clientY - startY)));
      setLayout(id, { w, h });
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  if (lay.hidden || zen) return null;

  const detached = lay.x !== undefined;
  const style: React.CSSProperties = detached
    ? {
        position: "fixed", left: lay.x, top: lay.y, zIndex: 40,
        width: lay.w, maxHeight: lay.h, overflow: "auto",
      }
    : { position: "relative" };

  return (
    <div
      ref={frameRef}
      className={`panel-frame${detached ? " detached" : ""}${lay.w ? " resized" : ""}`}
      style={style}
    >
      {/* hover grip bar */}
      <div className="panel-grip" onPointerDown={onGripDown} onDoubleClick={() => setLayout(id, { x: undefined, y: undefined, w: undefined, h: undefined })} title="drag to move · double-click to reset">
        <span className="grip-dots">⠿</span>
        <span className="grip-title">{title}</span>
        <button
          className="grip-hide"
          title="hide panel (restore from tray)"
          aria-label={`hide ${title} panel`}
          onPointerDown={(e) => e.stopPropagation()}
          onClick={() => setLayout(id, { hidden: true })}
        >
          ✕
        </button>
      </div>
      {children}
      {/* resize handle */}
      <div className="panel-resize" onPointerDown={onResizeDown} title="drag to resize">◢</div>
      {dragging && <div className="panel-drag-veil" />}
    </div>
  );
}

// ─── RestoreTray — bottom-left dock of hidden panels + layout reset ─────────
export function RestoreTray() {
  const all = useAllLayouts();
  const zen = useHolo((s) => s.zen);
  const hidden = Object.entries(all).filter(([, l]) => l.hidden);
  const touched = Object.keys(all).length > 0;
  if (zen || (!hidden.length && !touched)) return null;

  return (
    <div className="restore-tray">
      {hidden.map(([id]) => (
        <button key={id} className="mono tray-chip" onClick={() => setLayout(id, { hidden: false })} title="restore panel">
          ▢ {id.toUpperCase()}
        </button>
      ))}
      {touched && (
        <button className="mono tray-chip tray-reset" onClick={resetLayoutKeepHidden} title="snap all panels back to default positions">
          ⟲ RESET
        </button>
      )}
    </div>
  );
}

// keep TS happy about the unused export in some builds
void useLayout;
