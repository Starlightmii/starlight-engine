// P14-T1: fonts really load — Rajdhani + Share Tech Mono resolve (not fallback).
// Usage: node scripts/verify_p14_fonts.mjs
import { chromium } from "playwright";

const URL = process.env.HOLO_URL || "http://127.0.0.1:5177/?mock=1";
const browser = await chromium.launch({
  args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
});
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));

await page.goto(URL, { waitUntil: "domcontentloaded", timeout: 30000 });
await page.waitForTimeout(3000);

// document.fonts.check() returns true for system fallbacks too — so also
// require that actual webfont faces were registered AND fetched, and that
// the Google Fonts link exists in the DOM.
const fonts = await page.evaluate(() => {
  const faces = Array.from(document.fonts).map((f) => f.family + ":" + f.weight + ":" + f.status);
  return {
    link: !!document.querySelector('link[href*="fonts.googleapis"]'),
    faceCount: document.fonts.size,
    loaded: faces.filter((f) => f.endsWith(":loaded")),
    rajdhaniFace: faces.some((f) => f.includes("Rajdhani")),
    shareTechFace: faces.some((f) => f.includes("Share Tech Mono")),
  };
});
console.log("fonts:", JSON.stringify(fonts));

let ok = true;
const fail = (m) => { console.error("FAIL: " + m); ok = false; };
if (!fonts.link) fail("no Google Fonts <link> in DOM");
if (!fonts.rajdhaniFace) fail("no Rajdhani @font-face registered");
if (!fonts.shareTechFace) fail("no Share Tech Mono @font-face registered");
if (fonts.loaded.length < 2) fail("webfonts not actually fetched: " + JSON.stringify(fonts.loaded));
if (errors.length) fail("pageerrors: " + errors.join(" | "));

await browser.close();
console.log(ok ? "FONTS OK" : "FONTS FAILED");
process.exit(ok ? 0 : 1);
