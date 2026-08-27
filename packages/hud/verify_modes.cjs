// Cross-mode boot sweep: boots holo / ascii-persona / ascii-circle / wave
// modes and counts real (non-network) console errors in each. Guards against
// mode-specific regressions from the session's changes (P64-P68).
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const MODES = [
  { name: "holo", prefs: {} },
  { name: "ascii-persona", prefs: { uiMode: "ascii", asciiStyle: "persona" } },
  { name: "ascii-circle", prefs: { uiMode: "ascii", asciiStyle: "circle" } },
  { name: "wave", prefs: { uiMode: "wave" } },
];

(async () => {
  const browser = await chromium.launch({
    headless: true,
    args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--enable-webgl", "--ignore-gpu-blocklist"],
  });
  const results = [];
  for (const m of MODES) {
    const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
    await page.route("**/*fonts.googleapis.com/**", (r) => r.abort());
    await page.route("**/*fonts.gstatic.com/**", (r) => r.abort());
    const errors = [];
    page.on("console", (msg) => { if (msg.type() === "error") errors.push(msg.text().slice(0, 160)); });
    page.on("pageerror", (e) => errors.push("PAGEERROR: " + String(e).slice(0, 160)));
    await page.addInitScript((prefs) => {
      localStorage.clear();
      if (Object.keys(prefs).length) {
        localStorage.setItem("holodeck.prefs.v1", JSON.stringify(prefs));
      }
    }, m.prefs);
    let booted = false;
    try {
      await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
      await page.waitForTimeout(600);
      await page.keyboard.press("Enter"); // skip boot
      await sleep(6000); // run through phases
      booted = true;
    } catch { /* count as failure below */ }
    const real = errors.filter((e) => !/net::ERR|Failed to load resource|ECONNREFUSED|fetch/i.test(e));
    results.push({ mode: m.name, booted, total: errors.length, real: real.length, sample: real.slice(0, 3) });
    await page.close();
  }
  await browser.close();
  console.log(JSON.stringify(results, null, 2));
  const pass = results.every((r) => r.booted && r.real === 0);
  console.log(pass ? "MODE-SWEEP VERIFY: PASS — zero real errors in every mode" : "MODE-SWEEP VERIFY: FAIL");
  process.exit(pass ? 0 : 1);
})();
