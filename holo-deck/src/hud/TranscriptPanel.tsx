/**
 * TranscriptPanel — line 1 rolling ASRPartial (devanagari ok), line 2 streaming
 * LLM tokens, final transcript boxed with persona tag + verify score (§5).
 * Upgraded: blinking cursors, signal tiers, verify badge styling.
 */
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";
import { Panel } from "./primitives";

export default function TranscriptPanel() {
  const t = useEngine((s) => s.transcript);
  const tok = PERSONA_TOKENS[t.persona];

  return (
    <Panel title="TRANSCRIPT">
      {/* line 1: rolling ASR partial — tier 1 while active */}
      <div style={{ minHeight: 22 }}>
        <span className="mlabel" style={{ fontSize: 8 }}>ASR </span>
        <span
          className="data"
          style={{ fontSize: 12, color: t.asrPartial ? "var(--text)" : "var(--text-faint)" }}
        >
          {t.asrPartial || (t.turnActive ? "…" : "awaiting speech")}
          {t.asrPartial && <span className="cursor-blink" style={{ color: "var(--primary)" }}>▊</span>}
        </span>
      </div>

      {/* line 2: streaming LLM tokens — tier 1 while streaming */}
      <div style={{ minHeight: 22, marginTop: 4 }}>
        <span className="mlabel" style={{ fontSize: 8 }}>LLM </span>
        <span
          className="data"
          style={{ fontSize: 12, color: t.llmStream ? tok.highlight : "var(--text-faint)" }}
        >
          {t.llmStream.slice(-140) || "—"}
          {t.llmStream && <span className="cursor-blink" style={{ color: tok.primary }}>▊</span>}
        </span>
      </div>

      {/* final boxed transcript — tier 1, persona-tagged */}
      {t.asrFinal && (
        <div
          className="row-in"
          style={{
            marginTop: 8,
            padding: "6px 8px",
            border: `1px solid ${tok.primary}44`,
            borderLeft: `2px solid ${tok.primary}`,
            background: "rgba(0,0,0,0.25)",
          }}
        >
          <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 3 }}>
            <span className="mlabel" style={{ color: tok.primary, fontSize: 8 }}>
              {tok.name}
            </span>
            {t.verifyScore != null && (
              <span
                className="data tabular"
                style={{
                  fontSize: 9,
                  padding: "0 5px",
                  border: `1px solid ${t.verifyScore > 0.3 ? "var(--ok)" : "var(--warn)"}44`,
                  color: t.verifyScore > 0.3 ? "var(--ok)" : "var(--warn)",
                }}
              >
                ⬡ VERIFY {t.verifyScore.toFixed(2)}
              </span>
            )}
          </div>
          <div className="data" style={{ fontSize: 12, lineHeight: 1.5 }}>
            {t.asrFinal}
          </div>
        </div>
      )}
    </Panel>
  );
}
