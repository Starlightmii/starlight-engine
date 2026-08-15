/**
 * TranscriptPanel — line 1 rolling ASRPartial (devanagari ok), line 2 streaming
 * LLM tokens, final transcript boxed with persona tag + verify score (§5).
 */
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";

export default function TranscriptPanel() {
  const t = useEngine((s) => s.transcript);
  const tok = PERSONA_TOKENS[t.persona];

  return (
    <div className="holo-panel" style={{ width: "100%" }}>
      <div className="mlabel" style={{ color: "var(--primary)", marginBottom: 8 }}>
        ▸ TRANSCRIPT
      </div>

      {/* line 1: rolling ASR partial */}
      <div style={{ minHeight: 22 }}>
        <span className="mlabel" style={{ fontSize: 8 }}>ASR </span>
        <span className="data" style={{ fontSize: 12, color: t.asrPartial ? "var(--text)" : "var(--text-dim)" }}>
          {t.asrPartial || (t.turnActive ? "…" : "awaiting speech")}
          {t.asrPartial && <span style={{ color: "var(--primary)" }}>▊</span>}
        </span>
      </div>

      {/* line 2: streaming LLM tokens */}
      <div style={{ minHeight: 22, marginTop: 4 }}>
        <span className="mlabel" style={{ fontSize: 8 }}>LLM </span>
        <span className="data" style={{ fontSize: 12, color: t.llmStream ? tok.highlight : "var(--text-dim)" }}>
          {t.llmStream.slice(-140) || "—"}
          {t.llmStream && <span style={{ color: tok.primary }}>▊</span>}
        </span>
      </div>

      {/* final boxed transcript */}
      {t.asrFinal && (
        <div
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
                className="data"
                style={{
                  fontSize: 9,
                  color: t.verifyScore > 0.3 ? "var(--ok)" : "var(--warn)",
                }}
              >
                VERIFY {t.verifyScore.toFixed(2)}
              </span>
            )}
          </div>
          <div className="data" style={{ fontSize: 12, lineHeight: 1.5 }}>
            {t.asrFinal}
          </div>
        </div>
      )}
    </div>
  );
}
