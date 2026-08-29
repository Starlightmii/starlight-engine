// P1 luminance verification: NEW (5199) vs BASELINE worktree (5200).
// For each: ASCII-persona + WAVE modes. Asserts the brightening edits made
// the field measurably brighter/denser. Screenshots everything.
import { chromium } from "playwright";

const RESULTS = {};

async function measure(url, tag) {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const errs = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await page.goto(url + "/?noauto=1", { waitUntil: "load", timeout: 30000 }).catch(() => {});
  await page.waitForTimeout(5000); // boot + field settle

  // ASCII mode + persona style
  await page.keyboard.press("a");
  await page.waitForTimeout(1200);
  await page.keyboard.press("t");
  await page.waitForTimeout(1800);
  const ascii = await page.evaluate(() => {
    const cs = [...document.querySelectorAll("canvas")];
    let best = null;
    for (const c of cs) {
      let ctx; try { ctx = c.getContext("2d"); } catch { ctx = null; }
      if (!ctx) continue;
      const img = ctx.getImageData(0, 0, c.width, c.height).data;
      let nz = 0, sum = 0, n = 0, max = 0;
      for (let i = 0; i < img.length; i += 4) {
        const v = img[i] + img[i + 1] + img[i + 2];
        if (v > 30) { nz++; sum += v; n++; }
        if (v > max) max = v;
      }
      const cov = nz / (c.width * c.height);
      const mean = n ? sum / n / 3 : 0; // mean per-channel luminance of lit px
      if (!best || cov > best.cov) best = { cov, meanLit: Math.round(mean), max: Math.round(max / 3) };
    }
    return best || { none: true };
  });
  await page.screenshot({ path: `/tmp/p1_final_${tag}_ascii.png` });

  // WAVE mode
  await page.keyboard.press("w");
  await page.waitForTimeout(2200);
  const wave = await page.evaluate(() => {
    const cs = [...document.querySelectorAll("canvas")];
    let best = null;
    for (const c of cs) {
      let ctx; try { ctx = c.getContext("2d"); } catch { ctx = null; }
      if (!ctx) continue;
      const img = ctx.getImageData(0, 0, c.width, c.height).data;
      let nz = 0, sum = 0, n = 0, max = 0;
      for (let i = 0; i < img.length; i += 4) {
        const v = img[i] + img[i + 1] + img[i + 2];
        if (v > 30) { nz++; sum += v; n++; }
        if (v > max) max = v;
      }
      const cov = nz / (c.width * c.height);
      const mean = n ? sum / n / 3 : 0;
      if (!best || cov > best.cov) best = { cov, meanLit: Math.round(mean), max: Math.round(max / 3) };
    }
    return best || { none: true };
  });
  await page.screenshot({ path: `/tmp/p1_final_${tag}_wave.png` });

  await browser.close();
  RESULTS[tag] = { ascii, wave, pageErrors: errs.length, errs: errs.slice(0, 5) };
}

await measure("http://127.0.0.1:5200", "baseline");
await measure("http://127.0.0.1:5199", "new");

console.log(JSON.stringify(RESULTS, null, 1));

const A = RESULTS.baseline.ascii ?? {}, B = RESULTS.new.ascii ?? {};
const W = RESULTS.baseline.wave ?? {}, V = RESULTS.new.wave ?? {};
const pass =
  RESULTS.new.pageErrors === 0 &&
  (B.cov ?? 0) > (A.cov ?? 0) &&
  (V.cov ?? 0) > (W.cov ?? 0);
console.log(pass
  ? `\nPASS — coverage UP: ascii ${(A.cov * 100).toFixed(2)}%→${(B.cov * 100).toFixed(2)}%  wave ${(W.cov * 100).toFixed(2)}%→${(V.cov * 100).toFixed(2)}%, 0 page errors`
  : `\nCHECK — ascii ${(A.cov * 100).toFixed(2)}%→${(B.cov * 100).toFixed(2)}%  wave ${(W.cov * 100).toFixed(2)}%→${(V.cov * 100).toFixed(2)}%, errors=${RESULTS.new.pageErrors}`);
process.exit(pass ? 0 : 2);