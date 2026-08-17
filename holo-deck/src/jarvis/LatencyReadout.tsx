/**
 * LatencyReadout — bottom-right mono readout.
 * HOLO-DECK H2: the headline number is FIRST AUDIO (first_audio_out_ms — the
 * moment sound actually starts), NOT the raw turn total. Thresholds:
 *   GREEN < 4000ms · AMBER < 8000ms · RED >= 8000ms.
 * Secondary line shows the per-stage breakdown (asr / llm_ttft / tts_1st).
 */
import { useEngine } from "../store/useEngine";
import Shard from "./Shard";

function grade(ms: number | null | undefined): "green" | "amber" | "red" | "none" {
  if (ms == null) return "none";
  if (ms < 4000) return "green";
  if (ms < 8000) return "amber";
  return "red";
}

const GRADE_COLOR = {
  green: "var(--ok)",
  amber: "var(--warn)",
  red: "var(--alert)",
  none: "var(--text-faint)",
};

export default function LatencyReadout() {
  const stageMs = useEngine((s) => s.stageMs);
  const latency = useEngine((s) => s.latency);

  const firstAudio = stageMs.first_audio_out_ms ?? null;
  const g = grade(firstAudio);
  const color = GRADE_COLOR[g];

  const asr = stageMs.asr_ms;
  const ttft = stageMs.llm_ttft_ms;
  const tts1 = stageMs.tts_first_sentence_ms;

  return (
    <div style={{ position: "absolute", bottom: 22, right: 24, zIndex: 12, textAlign: "right" }}>
      <Shard>
        <div className="mlabel" style={{ fontSize: 9, marginBottom: 6 }}>FIRST AUDIO</div>
        <div
          className="data-big tabular text-glow"
          style={{ fontSize: 20, lineHeight: 1, color }}
        >
          {firstAudio != null ? `${Math.round(firstAudio)}` : "---"}
          <span style={{ fontSize: 10, color: "var(--text-faint)", marginLeft: 4 }}>ms</span>
        </div>
        {/* per-stage breakdown */}
        <div className="data tabular t3" style={{ fontSize: 9, marginTop: 7, lineHeight: 1.5 }}>
          asr {asr != null ? asr : "--"} · ttft {ttft != null ? ttft : "--"} · tts1{" "}
          {tts1 != null ? tts1 : "--"}
        </div>
        <div className="data tabular t3" style={{ fontSize: 9, marginTop: 2 }}>
          turn p95 {latency.p95_ms != null ? `${Math.round(latency.p95_ms)}ms` : "---"} · n=
          {latency.count}
        </div>
      </Shard>
    </div>
  );
}
