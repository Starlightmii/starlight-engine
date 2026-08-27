// Isolated test of BLUEPRINT #6 setUiMode transition logic.
// Replicates the zustand setUiMode exactly (minus matchMedia) to confirm the
// dissolve→reform timer actually swaps uiMode. Run: node scripts/test_setUiMode.mjs
let state = { uiMode: "ascii", transition: null, transitionTimer: undefined, calmMode: false };
const listeners = new Set();
function set(patch) { Object.assign(state, typeof patch === "function" ? patch(state) : patch); }
function get() { return state; }
// stub matchMedia → not reduced
globalThis.window = { matchMedia: () => ({ matches: false }), clearTimeout, setTimeout };

const setUiMode = (m) => {
  const s = get();
  if (m === s.uiMode) return;
  const reduced = s.calmMode || (typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  if (reduced) { set({ uiMode: m, transition: null }); return; }
  if (s.transitionTimer) window.clearTimeout(s.transitionTimer);
  set({ transition: { from: s.uiMode, to: m, phase: "dissolve" } });
  const timer = window.setTimeout(() => {
    set({ uiMode: m, transition: { from: s.uiMode, to: m, phase: "reform" } });
    const t2 = window.setTimeout(() => set({ transition: null, transitionTimer: undefined }), 480);
    set({ transitionTimer: t2 });
  }, 300);
  set({ transitionTimer: timer });
};

console.log("start:", state.uiMode, "transition:", state.transition);
setUiMode("holo");
console.log("after call (dissolve):", state.uiMode, JSON.stringify(state.transition));
setTimeout(() => {
  console.log("after 350ms (reform):", state.uiMode, JSON.stringify(state.transition));
  setTimeout(() => {
    console.log("after 900ms (settled):", state.uiMode, JSON.stringify(state.transition));
    const pass = state.uiMode === "holo" && state.transition === null;
    console.log(pass ? "PASS — mode switched to holo and transition cleared" : "FAIL — mode did not settle");
    process.exit(pass ? 0 : 1);
  }, 600);
}, 350);
