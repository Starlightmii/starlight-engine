/**
 * ErrorBoundary — if anything throws (3D scene, panel, network parse), the app
 * degrades to a themed SYSTEM FAULT screen instead of white-screening.
 * Critical robustness for a 24/7 ambient HUD.
 */
import { Component, type ReactNode } from "react";

interface Props { children: ReactNode }
interface State { error: Error | null }

export default class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: { componentStack?: string }) {
    // surface to console for debugging; no external reporting (frontend-only)
    console.error("[holo] SYSTEM FAULT:", error, info.componentStack);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div
        style={{
          position: "fixed", inset: 0, background: "var(--bg)",
          display: "flex", flexDirection: "column", alignItems: "center",
          justifyContent: "center", gap: 18, fontFamily: "var(--font-mono)",
          color: "var(--text)", zIndex: 9999,
        }}
      >
        <div style={{ fontSize: 42, color: "var(--alert)", letterSpacing: 6 }}>⬡</div>
        <div style={{ fontFamily: "var(--font-head)", fontSize: 20, letterSpacing: 4, color: "var(--alert)" }}>
          SYSTEM FAULT
        </div>
        <div style={{ fontSize: 12, color: "var(--text-dim)", maxWidth: 480, textAlign: "center", lineHeight: 1.6 }}>
          The holographic interface hit an unrecoverable error.
          <br />
          <span style={{ color: "var(--warn)" }}>{String(this.state.error.message || this.state.error).slice(0, 200)}</span>
        </div>
        <button
          onClick={() => window.location.reload()}
          style={{
            marginTop: 8, padding: "10px 28px", background: "transparent",
            border: "1px solid var(--alert)", color: "var(--alert)",
            fontFamily: "var(--font-head)", fontSize: 12, letterSpacing: 3,
            cursor: "pointer",
          }}
        >
          REINITIALIZE
        </button>
        <a href="?view=mission" style={{ color: "var(--text)", fontSize: 13 }}>
          Back to Mission Control (no 3D required)
        </a>
      </div>
    );
  }
}
