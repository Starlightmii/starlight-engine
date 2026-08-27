// Clean-boot console-error check in DEFAULT holo mode.
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const browser = await chromium.launch({
    headless: true,
    args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--enable-webgl", "--ignore-gpu-blocklist"],
  });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await page.route("**/*fonts.googleapis.com/**", (r) => r.abort());
  await page.route("**/*fonts.gstatic.com/**", (r) => r.abort());
  const errors = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text().slice(0, 160)); });
  page.on("pageerror", (e) => errors.push("PAGEERROR: " + String(e).slice(0, 160)));
  await page.addInitScript(() => { localStorage.clear(); }); // default holo mode
  await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
  await page.waitForTimeout(600);
  await page.keyboard.press("Enter"); // skip boot
  await sleep(6000); // let the scene run through phases
  // filter benign network errors (backend offline in probe env)
  const real = errors.filter((e) =>
    !/net::ERR|Failed to load resource|ECONNREFUSED|fetch/i.test(e)
  );
  console.log("total console errors:", errors.length);
  console.log("real (non-network) errors:", real.length);
  real.slice(0, 10).forEach((e) => console.log("  -", e));
  await browser.close();
  process.exit(real.length === 0 ? 0 : 1);
})();
