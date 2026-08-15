/**
 * ASCII avatar frames (§6) — 46x22 char faces per persona.
 * moonlight: round face + moon glyph · zero_two: horns + smirk.
 * Mouth frames 0-3 from avatar_state.mouth; blink; brows from emotion.
 */
import type { PersonaId, EmotionState } from "../store/useEngine";

export const FACE_W = 46;
export const FACE_H = 22;

// mouth frames: closed → wide open
const MOUTHS = [
  ["  .─────.  "],          // 0 closed soft smile
  ["  \\_____/  "],          // 1 parted
  ["  │░░░░░│  "],          // 2 open
  ["  │▓▓▓▓▓│  "],          // 3 wide (talking peak)
];

// zero_two smirk variants (she never fully loses the smirk)
const ZT_MOUTHS = [
  ["  .─────╮  "],
  ["  \\_____╮  "],
  ["  │░░░░░╮  "],
  ["  │▓▓▓▓▓╮  "],
];

const EYES_OPEN = ["( ◕ )", "( ◕ )"];
const EYES_BLINK = ["( ─ )", "( ─ )"];
const ZT_EYES_OPEN = ["( ◉ )", "( ◉ )"];

function brow(energy: number, humor: number, side: "L" | "R"): string {
  const lift = energy * 0.6 + humor * 0.4;
  if (lift > 0.65) return side === "L" ? " ╱▔▔╲ " : " ╱▔▔╲ ";
  if (lift > 0.4) return " ▔▔▔▔▔ ";
  return " ───── ";
}

function center(line: string, width = FACE_W): string {
  const pad = Math.max(0, Math.floor((width - [...line].length) / 2));
  return " ".repeat(pad) + line;
}

export interface FaceOpts {
  mouth: number; // 0-1 → mapped to frames 0-3
  blink: boolean;
  emotion: EmotionState;
}

/** Render a 22-line face for the persona. */
export function renderFace(persona: PersonaId, o: FaceOpts): string[] {
  const mouthFrame = Math.min(3, Math.max(0, Math.round(o.mouth * 3)));
  const eyes = o.blink
    ? EYES_BLINK
    : persona === "zero_two"
      ? ZT_EYES_OPEN
      : EYES_OPEN;
  const mouth = (persona === "zero_two" ? ZT_MOUTHS : MOUTHS)[mouthFrame][0];
  const bL = brow(o.emotion.energy, o.emotion.humor, "L");
  const bR = brow(o.emotion.energy, o.emotion.humor, "R");

  const lines: string[] = [];

  if (persona === "moonlight") {
    lines.push(center("☾"));
    lines.push(center("·  ˚  ✧  ˚  ·"));
    lines.push(center(".─────────────────."));
    lines.push(center("╱                   ╲"));
    lines.push(center("│                   │"));
    lines.push(center(`│  ${bL}   ${bR}  │`));
    lines.push(center(`│  ${eyes[0]}   ${eyes[1]}  │`));
    lines.push(center("│                   │"));
    lines.push(center("│        ◦          │"));
    lines.push(center(`│     ${mouth}     │`));
    lines.push(center("│                   │"));
    lines.push(center("╲                   ╱"));
    lines.push(center("'─────────────────'"));
    lines.push(center("moonlight · qiqi voice"));
  } else {
    lines.push(center("╲               ╱"));
    lines.push(center(" ╲    .───.    ╱   ♡"));
    lines.push(center("  ╲  ╱     ╲  ╱"));
    lines.push(center("   ╲│       │╱"));
    lines.push(center(".─────────────────."));
    lines.push(center("│                   │"));
    lines.push(center(`│  ${bL}   ${bR}  │`));
    lines.push(center(`│  ${eyes[0]}   ${eyes[1]}  │`));
    lines.push(center("│        ◦          │"));
    lines.push(center(`│     ${mouth}     │`));
    lines.push(center("│                   │"));
    lines.push(center("╲                   ╱"));
    lines.push(center("'─────────────────'"));
    lines.push(center("zero two · mi voice"));
  }

  // pad to FACE_H
  while (lines.length < FACE_H) lines.push("");
  return lines.slice(0, FACE_H);
}
