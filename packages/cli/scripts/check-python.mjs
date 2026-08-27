#!/usr/bin/env node
// postinstall sanity check — the engine core is Python; npm only ships the
// frontend modules + this launcher. Fail soft (|| true in package.json).
import { spawnSync } from "node:child_process";

const py = process.env.STARLIGHT_PYTHON || "python3";
const r = spawnSync(py, ["--version"], { encoding: "utf8" });
if (r.status !== 0) {
  console.warn("⚠ @starlight/cli: python3 not found — the engine core needs Python 3.10+.");
  console.warn("  Set STARLIGHT_PYTHON=/path/to/python to override.");
} else {
  console.log(`✓ @starlight/cli installed (engine core: ${r.stdout.trim() || r.stderr.trim()})`);
}
