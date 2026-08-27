/**
 * TalkBox — type to talk. Consumes the PRE-EXISTING voice-loop endpoint
 * POST /chat (:8760, via /loop proxy). Frontend-only: no engine changes.
 * The loop speaks the reply aloud, so the HUD animates via SSE as usual.
 */
import { useRef, useState } from "react";
import { useHolo } from "../store/holo";
import { SoundFX } from "../sound/SoundFX";

export default function TalkBox() {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [reply, setReply] = useState<string>("");
  const [error, setError] = useState<string>("");
  const inputRef = useRef<HTMLInputElement>(null);
  const persona = useHolo((s) => s.persona);
  const pcolor = persona === "zero_two" ? "var(--zero-two)" : "var(--moonlight)";

  const send = async () => {
    const msg = text.trim();
    if (!msg || busy) return;
    setBusy(true);
    setError("");
    setReply("");
    setText("");
    // reflect in the store so the transcript panel shows what was "said"
    useHolo.getState().ingest("ASRCompleted", { transcript: msg, source: "text" });
    SoundFX.send(); // tiny blip — message sent (off by default)
    try {
      const r = await fetch("/loop/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: msg }),
      });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const d = await r.json();
      setReply(d.response ?? "(no response field)");
    } catch (e) {
      setError(e instanceof Error ? e.message : "request failed");
    } finally {
      setBusy(false);
      inputRef.current?.focus();
    }
  };

  return (
    <div className="shard" style={{ width: "min(420px, calc(100vw - 48px))", padding: "8px 12px" }}>
      <div className="micro-label" style={{ marginBottom: 6 }}>
        TALK · TEXT INPUT {busy && <span style={{ color: "var(--warn)" }}>· THINKING…</span>}
      </div>
      <div style={{ display: "flex", gap: 8 }}>
        <input
          ref={inputRef}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") send(); e.stopPropagation(); }}
          placeholder="type to talk…"
          aria-label="talk to her — type and press enter"
          spellCheck={false}
          style={{
            flex: 1, background: "var(--surface-2)",
            border: "1px solid var(--border-standard)", borderRadius: 8, color: "var(--text)",
            fontFamily: "var(--font-mono)", fontSize: 13, padding: "7px 12px",
            outline: "none", letterSpacing: "0.01em",
            transition: "border-color 0.15s ease, background-color 0.15s ease",
          }}
        />
        <button
          onClick={send}
          disabled={busy || !text.trim()}
          className="head-font"
          style={{
            fontSize: 11, letterSpacing: "0.03em", padding: "6px 14px",
            background: busy ? "var(--surface-2)" : "rgba(255,255,255,0.08)",
            border: "1px solid var(--border-standard)", borderRadius: 8, color: "var(--text)",
            cursor: busy ? "wait" : "pointer", opacity: busy || !text.trim() ? 0.5 : 1,
          }}
        >
          SEND
        </button>
      </div>
      {reply && (
        <div className="mono" style={{ fontSize: 12, color: pcolor, marginTop: 8, lineHeight: 1.6 }}>
          ◂ {reply}
        </div>
      )}
      {error && (
        <div className="mono" style={{ fontSize: 11, color: "var(--alert)", marginTop: 8 }}>
          ⚠ {error}
        </div>
      )}
    </div>
  );
}
