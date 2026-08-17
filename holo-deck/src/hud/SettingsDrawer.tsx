/**
 * SettingsDrawer — HOLO-DECK H3 SETTINGS.
 * Slide-in from the right. Three sections:
 *  1. master.yaml toggles (GET/POST /toggles on :8771) — bool switches +
 *     providers.tts (TTS MODE) and providers.llm (LLM MODE) selectors.
 *  2. VOICE PIPELINE (live from :8760/config) — vad silence, speech
 *     confidence, wake thresholds, barge-in threshold/duration.
 * All writes are live hot-reload; master.yaml keys persist across restarts.
 */
import { useEffect, useState } from "react";
import { useEngine } from "../store/useEngine";
import {
  fetchToggles, postToggle,
  fetchVoiceConfig, postVoiceConfig, type VoiceConfig,
} from "../net/engineSocket";

const TTS_MODES = ["gpt_sovits_opt", "kokoro_base", "edge_tts"];
const LLM_MODES = ["cloud_omni", "local", "both"];

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "6px 0", borderBottom: "1px solid rgba(255,255,255,0.04)", gap: 8 }}>
      <span className="data" style={{ fontSize: 10, color: "var(--text-dim)", whiteSpace: "nowrap" }}>{label}</span>
      {children}
    </div>
  );
}

function NumInput({ value, onCommit, step = 0.05, min = 0, max = 5, busy }: {
  value: number; onCommit: (v: number) => void; step?: number; min?: number; max?: number; busy?: boolean;
}) {
  const [v, setV] = useState(String(value));
  useEffect(() => setV(String(value)), [value]);
  return (
    <input
      type="number" step={step} min={min} max={max}
      value={v}
      disabled={busy}
      onChange={(e) => setV(e.target.value)}
      onBlur={() => {
        const n = parseFloat(v);
        if (!isNaN(n) && n !== value) onCommit(n);
      }}
      onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()}
      style={{
        width: 64, background: "rgba(255,255,255,0.04)", border: "1px solid var(--panel-border)",
        color: "var(--highlight)", fontFamily: "var(--font-mono)", fontSize: 11,
        padding: "3px 6px", outline: "none", textAlign: "right", opacity: busy ? 0.4 : 1,
      }}
    />
  );
}

export default function SettingsDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  const toggles = useEngine((s) => s.toggles);
  const [busy, setBusy] = useState<string | null>(null);
  const [vc, setVc] = useState<VoiceConfig | null>(null);

  useEffect(() => {
    if (!open) return;
    void fetchToggles();
    void fetchVoiceConfig().then((c) => c && setVc(c));
  }, [open]);

  const flip = async (key: string, value: unknown) => {
    setBusy(key);
    await postToggle(key, value);
    await fetchToggles();
    setBusy(null);
  };

  const commitVoice = async (patch: VoiceConfig, key: string) => {
    setBusy(key);
    const ok = await postVoiceConfig(patch);
    if (ok) {
      const fresh = await fetchVoiceConfig();
      if (fresh) setVc(fresh);
    }
    setBusy(null);
  };

  const boolKeys = Object.entries(toggles).filter(([, v]) => typeof v === "boolean");
  const ttsMode = String(toggles["tts"] ?? "");
  const llmMode = String(toggles["llm"] ?? "");

  return (
    <div
      style={{
        position: "fixed", top: 0, right: 0, bottom: 0, width: 320, zIndex: 100,
        transform: open ? "translateX(0)" : "translateX(105%)",
        transition: "transform 220ms ease",
        background: "rgba(8, 12, 22, 0.96)",
        borderLeft: "1px solid var(--panel-border)",
        padding: "16px 18px", overflowY: "auto", backdropFilter: "blur(8px)",
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
        <span className="mlabel" style={{ fontSize: 11 }}>SETTINGS</span>
        <button className="holo-btn" onClick={onClose}>✕</button>
      </div>

      {/* ── MODES ── */}
      <div className="mlabel" style={{ marginBottom: 6, color: "var(--primary)" }}>MODES · master.yaml</div>
      <Row label="tts.mode">
        <select
          value={ttsMode}
          onChange={(e) => flip("providers.tts", e.target.value)}
          style={{ background: "rgba(255,255,255,0.04)", border: "1px solid var(--panel-border)", color: "var(--highlight)", fontFamily: "var(--font-mono)", fontSize: 10, padding: "3px 6px", outline: "none" }}
        >
          {!TTS_MODES.includes(ttsMode) && ttsMode && <option value={ttsMode}>{ttsMode}</option>}
          {TTS_MODES.map((m) => <option key={m} value={m}>{m}</option>)}
        </select>
      </Row>
      <Row label="llm.mode">
        <select
          value={llmMode}
          onChange={(e) => flip("providers.llm", e.target.value)}
          style={{ background: "rgba(255,255,255,0.04)", border: "1px solid var(--panel-border)", color: "var(--highlight)", fontFamily: "var(--font-mono)", fontSize: 10, padding: "3px 6px", outline: "none" }}
        >
          {!LLM_MODES.includes(llmMode) && llmMode && <option value={llmMode}>{llmMode}</option>}
          {LLM_MODES.map((m) => <option key={m} value={m}>{m}</option>)}
        </select>
      </Row>

      {/* ── TOGGLES ── */}
      <div className="mlabel" style={{ margin: "14px 0 6px", color: "var(--primary)" }}>TOGGLES</div>
      {boolKeys.map(([k, v]) => (
        <Row key={k} label={k}>
          <button
            className={`holo-btn ${v ? "active" : ""}`}
            style={{ opacity: busy === k ? 0.4 : 1, minWidth: 44 }}
            onClick={() => flip(k, !v)}
          >
            {v ? "ON" : "OFF"}
          </button>
        </Row>
      ))}

      {/* ── VOICE PIPELINE (live :8760) ── */}
      <div className="mlabel" style={{ margin: "14px 0 6px", color: "var(--primary)" }}>VOICE PIPELINE · live</div>
      {vc ? (
        <>
          <Row label="vad silence (s)">
            <NumInput value={vc.vad?.silence_threshold ?? 0.9} min={0.1} max={5} step={0.1} busy={busy === "vad.silence"}
              onCommit={(n) => commitVoice({ vad: { silence_threshold: n } }, "vad.silence")} />
          </Row>
          <Row label="vad speech conf">
            <NumInput value={vc.vad?.speech_confidence ?? 0.35} min={0.05} max={0.95} step={0.05} busy={busy === "vad.conf"}
              onCommit={(n) => commitVoice({ vad: { speech_confidence: n } }, "vad.conf")} />
          </Row>
          <Row label="wake · moonlight">
            <NumInput value={vc.wake?.threshold?.moonlight ?? 0.3} min={0.01} max={1} step={0.05} busy={busy === "wake.m"}
              onCommit={(n) => commitVoice({ wake: { threshold: { moonlight: n } } }, "wake.m")} />
          </Row>
          <Row label="wake · zero_two">
            <NumInput value={vc.wake?.threshold?.zero_two ?? 0.15} min={0.01} max={1} step={0.05} busy={busy === "wake.z"}
              onCommit={(n) => commitVoice({ wake: { threshold: { zero_two: n } } }, "wake.z")} />
          </Row>
          <Row label="barge-in rms">
            <NumInput value={vc.barge_in?.rms_threshold ?? 0.12} min={0.01} max={1} step={0.01} busy={busy === "bi.rms"}
              onCommit={(n) => commitVoice({ barge_in: { rms_threshold: n } }, "bi.rms")} />
          </Row>
          <Row label="barge-in dur (s)">
            <NumInput value={vc.barge_in?.rms_duration ?? 0.5} min={0.05} max={3} step={0.1} busy={busy === "bi.dur"}
              onCommit={(n) => commitVoice({ barge_in: { rms_duration: n } }, "bi.dur")} />
          </Row>
        </>
      ) : (
        <div className="data" style={{ fontSize: 10, color: "var(--text-dim)" }}>voice loop offline (:8760)</div>
      )}

      <div className="mlabel" style={{ marginTop: 14, fontSize: 8, color: "var(--text-dim)" }}>
        MODES+TOGGLES PERSIST TO master.yaml · VOICE PIPELINE IS LIVE (RESETS ON RESTART)
      </div>
    </div>
  );
}
