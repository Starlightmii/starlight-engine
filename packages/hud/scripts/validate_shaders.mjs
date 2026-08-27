// Validate the core GLSL shaders standalone via glslangValidator.
// three.js injects a prelude (position, matrices, gl_PointSize, etc.) —
// we prepend those declarations so the extracted source compiles as-is.
import { readFileSync, writeFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { execFileSync } from "node:child_process";

const src = readFileSync(new URL("../src/three/shaders.ts", import.meta.url), "utf8");

function extract(name) {
  const m = src.match(new RegExp(`export const ${name} = /\\* glsl \\*/ \`([\\s\\S]*?)\`;`));
  if (!m) throw new Error(`shader ${name} not found`);
  return m[1];
}

// Declarations three.js prepends for a ShaderMaterial on <points>.
const prelude = `
precision highp float;
attribute vec3 position;
uniform mat4 modelViewMatrix;
uniform mat4 projectionMatrix;
uniform mat3 normalMatrix;
`;

const dir = mkdtempSync(join(tmpdir(), "glsl-"));
const vert = extract("coreVertex");
const frag = extract("coreFragment");
writeFileSync(join(dir, "core.vert"), prelude + vert);
writeFileSync(join(dir, "core.frag"), "precision highp float;\n" + frag);

let ok = true;
for (const f of ["core.vert", "core.frag"]) {
  const p = join(dir, f);
  try {
    const out = execFileSync("glslangValidator", [p], { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
    console.log(f, "OK");
  } catch (e) {
    ok = false;
    console.error(f, "FAILED:\n", e.stdout || "", e.stderr || "");
  }
}
process.exit(ok ? 0 : 1);
