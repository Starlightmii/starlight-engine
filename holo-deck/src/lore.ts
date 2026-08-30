/**
 * LORE CATALOG (P8c §6.2) — Starlight's real memory nodes.
 *
 * Per-persona universes + SHARED bridges. Read-only sources override the
 * catalog (memory/recent, timeline, services, resources); the catalog is the
 * always-present base layer and the offline/mock source of truth.
 */
import type { Persona } from "./store";

export type ClusterId = "MEMORY" | "EMOTION" | "VOICE" | "TIMELINE" | "AGENTS" | "RELATIONS";

export interface LoreNode {
  id: string;
  label: string;
  cluster: ClusterId;
  persona: Persona | "shared";
}

export const CLUSTER_HUE: Record<ClusterId, string> = {
  MEMORY: "#A78BFA",
  EMOTION: "#F472B6",
  VOICE: "#34D399",
  TIMELINE: "#FBBF24",
  AGENTS: "#60A5FA",
  RELATIONS: "#94A3B8",
};

const MOONLIGHT_LORE: Array<[string, ClusterId]> = [
  ["qiqi_first_words", "MEMORY"], ["int16_wake_fix", "MEMORY"], ["fp16_squeeze_1375MB", "MEMORY"],
  ["starlight_embedding_0.98", "MEMORY"], ["warm_window_120s", "MEMORY"], ["asr_watchdog_5.7s", "TIMELINE"],
  ["omniroute_fastest", "AGENTS"], ["guardian_timer", "AGENTS"], ["phrase_cache_20", "VOICE"],
  ["kokoro_fallback", "VOICE"], ["wake_model_moonlight_v1", "VOICE"], ["semantic_vad_0.3s", "VOICE"],
  ["barge_in_400ms", "VOICE"], ["holo_P1_field", "MEMORY"], ["holo_P2_lifestate", "MEMORY"],
  ["holo_P3_mindgraph", "MEMORY"], ["holo_P4_realdata", "MEMORY"],
];
const ZERO_TWO_LORE: Array<[string, ClusterId]> = [
  ["hu_tao_e50_s5200", "MEMORY"], ["zero_two_wake_0.84_0.94", "VOICE"], ["mi_fp16_1258MB", "MEMORY"],
  ["playful_prompt", "EMOTION"], ["darling_backchannel", "EMOTION"], ["pink_theme_F472B6", "EMOTION"],
  ["zero_two_wake_model_v1", "VOICE"], ["gesture_universe_p8", "MEMORY"],
];
const SHARED_LORE: Array<[string, ClusterId]> = [
  ["starlight_owner", "RELATIONS"], ["voice_loop_complete", "RELATIONS"], ["dual_residence", "RELATIONS"],
  ["vram_budget_5500", "TIMELINE"], ["parakeet_unified_decision", "RELATIONS"], ["pure_english_pivot", "RELATIONS"],
];

export function buildLoreCatalog(): LoreNode[] {
  const out: LoreNode[] = [];
  for (const [label, cluster] of MOONLIGHT_LORE) out.push({ id: `moon:${label}`, label, cluster, persona: "moonlight" });
  for (const [label, cluster] of ZERO_TWO_LORE) out.push({ id: `zt:${label}`, label, cluster, persona: "zero_two" });
  for (const [label, cluster] of SHARED_LORE) out.push({ id: `sh:${label}`, label, cluster, persona: "shared" });
  return out;
}

/**
 * Force-ish 3D layout for a persona's constellation shape target:
 * clusters sit on their own orbital shells (hue-stable), lore nodes
 * scattered around their cluster anchor with deterministic jitter.
 * Deterministic — same input → same layout (stable morphs).
 */
export function layoutConstellation(nodes: LoreNode[], persona: Persona): Float32Array {
  const mine = nodes.filter((n) => n.persona === persona || n.persona === "shared");
  const n = mine.length;
  const out = new Float32Array(n * 3);
  // cluster anchors on a ring, facing the OTHER universe (relation = bridge)
  const clusterIds: ClusterId[] = ["MEMORY", "EMOTION", "VOICE", "TIMELINE", "AGENTS", "RELATIONS"];
  const anchors = new Map<string, [number, number, number]>();
  clusterIds.forEach((c, i) => {
    const a = (i / clusterIds.length) * Math.PI * 2 + (persona === "moonlight" ? 0.3 : -0.3);
    const r = 0.72;
    anchors.set(c, [Math.cos(a) * r, Math.sin(a * 1.4) * 0.34, Math.sin(a) * r]);
  });
  const h = (x: number) => {
    const s = Math.sin(x * 127.1 + 311.7) * 43758.5453;
    return s - Math.floor(s);
  };
  mine.forEach((node, i) => {
    const anchor = anchors.get(node.cluster)!;
    // deterministic scatter around the anchor (tighter for shared nodes)
    const spread = node.persona === "shared" ? 0.16 : 0.3;
    out[i * 3] = anchor[0] + (h(i * 1.3) - 0.5) * spread * 2;
    out[i * 3 + 1] = anchor[1] + (h(i * 2.7) - 0.5) * spread * 1.4;
    out[i * 3 + 2] = anchor[2] + (h(i * 5.1) - 0.5) * spread * 2;
  });
  return out;
}

/** Lore→count mapping for universes: how many dots each node owns. */
export function loreWeight(node: LoreNode): number {
  return node.persona === "shared" ? 3 : 5;
}
