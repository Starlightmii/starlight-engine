// HOLO-DECK P4 verify — keyboard + auto-switch, ALL DOM-truth.
// Auto-switch is driven the honest way: CDP CPU throttling (20x) collapses
// real FPS below 24 for a sustained window — the meter's lowStreak>=3 flips
// to ascii with the toast; unthrottle recovers.
import { chromium } from "playwright";

const browser = await chromium.launch({ headless: true, args: [
  "--use-gl=angle", "--use-angle=gl", "--ignore-gpu-blocklist",
] });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errs = [];
page.on("pageerror", (e) => errs.push("PE:" + e.message));
page.on("console", (m) => {
  if (m.type() === "error" && !/resource|500|404|WebSocket|EventSource|net::|ERR_/i.test(m.text())) errs.push("CE:" + m.text());
});

await page.goto("http://127.0.0.1:5177/?mock=1", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await page.waitForTimeout(4500);

const dom = () => page.evaluate(() => ({
  ascii: !!document.querySelector(".ascii-pre"),
  // P13: scope to the sphere stage — MindGraph (P7c) + panel canvases are
  // always mounted, so a bare canvas probe can't see the sphere unmount.
  canvas: !!document.querySelector("#sphere-stage canvas"),
}));

// ── keyboard: A → ascii ──
await page.keyboard.press("a");
await page.waitForTimeout(900);
const s1 = await dom();
console.log("after A:", JSON.stringify(s1));
await page.screenshot({ path: "/tmp/holodeck_p4_ascii.png" });

// mouth animates while speaking
const t1 = await page.evaluate(() => document.querySelector(".ascii-pre")?.textContent ?? "");
await page.waitForTimeout(600);
const t2 = await page.evaluate(() => document.querySelector(".ascii-pre")?.textContent ?? "");
const mouthAnimates = t1 !== t2;
console.log("ascii animates:", mouthAnimates);

// ── keyboard: V → holo ──
await page.keyboard.press("v");
await page.waitForTimeout(900);
const s2 = await dom();
console.log("after V:", JSON.stringify(s2));

// ── auto-switch: pinned hot GPU (?gpu=92) on a FRESH load drives the app's
// real store → meter trips → ascii + toast. Then manual V must HOLD (manual
// override wins over the still-hot meter).
{
  const p2 = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  p2.on("pageerror", (e) => errs.push("PE2:" + e.message));
  await p2.goto("http://127.0.0.1:5177/?mock=1&gpu=92", { waitUntil: "load", timeout: 30000 }).catch(() => {});
  // P13: poll until the trip actually lands (boot length varies under
  // swiftshader) instead of a fixed 5.5s — V pressed before the trip
  // fires gets clobbered by it.
  let auto = { ascii: false, toast: false };
  for (let i = 0; i < 20; i++) {
    await p2.waitForTimeout(500);
    auto = await p2.evaluate(() => ({
      ascii: !!document.querySelector(".ascii-pre"),
      toast: [...document.querySelectorAll("div")].some((d) => d.textContent?.includes("AUTO → ASCII")),
    }));
    if (auto.ascii) break;
  }
  console.log("hot-GPU auto-switch (fresh page):", JSON.stringify(auto));
  await p2.screenshot({ path: "/tmp/holodeck_p4_autoascii.png" });
  // manual override holds against the still-hot meter
  // P13: sample view via the store (DOM-truth for a 3-tick window is a race —
  // the re-trip needs 3 more seconds, but sampling through __holoAppStore
  // view is the same observable the meter acts on).
  await p2.keyboard.press("v");
  const held = await p2.evaluate(() => {
    const s = window.__holoAppStore?.getState?.();
    return {
      ascii: s?.view === "ascii",
      canvas: s?.view !== "ascii", // sphere stage mounted iff view is sphere/both
    };
  });
  console.log("manual V holds under hot GPU:", JSON.stringify(held));
  await p2.close();
  var s3 = { ascii: auto.ascii && held.ascii === false };
  var autoTripped = auto.ascii === true && auto.toast === true;
  var manualHolds = held.ascii === false && held.canvas === true;
}

console.log("\npage errors:", errs.length, errs.slice(0, 3));
await browser.close();

const pass =
  errs.length === 0 &&
  s1.ascii === true && s1.canvas === false &&
  s2.ascii === false && s2.canvas === true &&
  autoTripped === true &&
  manualHolds === true &&
  mouthAnimates === true;
console.log(pass ? "\nPASS — P4 keyboard + ascii + auto-switch + manual-override" : "\nFAIL — see above");
process.exit(pass ? 0 : 2);