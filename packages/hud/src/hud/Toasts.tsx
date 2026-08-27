/**
 * Toasts — transient notifications (bottom-left stack).
 * store.pushToast(msg, kind) → auto-dismiss 3.5s. Used for persona switch
 * confirmations, toggle results, errors — feedback for every action.
 */
import { useHolo } from "../store/holo";

const KIND_COLOR: Record<string, string> = {
  info: "var(--cyan)",
  ok: "var(--ok)",
  warn: "var(--warn)",
  alert: "var(--alert)",
};

export default function Toasts() {
  const toasts = useHolo((s) => s.toasts);
  if (toasts.length === 0) return null;
  return (
    <div
      aria-live="polite"
      role="status"
      style={{ position: "absolute", left: 14, bottom: 90, zIndex: 50, display: "flex", flexDirection: "column", gap: 6 }}
    >
      {toasts.map((t) => (
        <div
          key={t.id}
          className="mono"
          style={{
            fontSize: 11, padding: "6px 12px", letterSpacing: "0.02em", borderRadius: 8,
            color: KIND_COLOR[t.kind] ?? "var(--cyan)",
            background: "rgba(13,18,26,0.85)", backdropFilter: "blur(12px)",
            border: `1px solid ${KIND_COLOR[t.kind] ?? "var(--glass-border)"}`,
            boxShadow: `0 2px 10px ${KIND_COLOR[t.kind] ?? "transparent"}22`,
            animation: "toastIn 0.25s ease-out",
          }}
        >
          ▸ {t.msg}
        </div>
      ))}
    </div>
  );
}
