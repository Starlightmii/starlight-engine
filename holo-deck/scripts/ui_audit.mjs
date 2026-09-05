// UI/UX audit: capture the FULL chrome (boot -> HUD, panels, help, options)
import { chromium } from "playwright";
const browser = await chromium.launch({ args: ["--use-gl=angle", "--use-angle=swiftshader", "--no-sandbox"] });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
await page.goto("http://127.0.0.1:5174/?noauto=1", { waitUntil: "domcontentloaded", timeout: 30000 });
await page.waitForFunction(() => !document.querySelector(".boot"), null, { timeout: 20000 });
await page.waitForTimeout(2500);
await page.screenshot({ path: "/tmp/ui_audit_hud.png" });
await page.keyboard.press("o"); await page.waitForTimeout(700);
await page.screenshot({ path: "/tmp/ui_audit_options.png" });
await page.keyboard.press("Escape"); await page.waitForTimeout(400);
await page.keyboard.press("?"); await page.waitForTimeout(700);
await page.screenshot({ path: "/tmp/ui_audit_help.png" });
await page.keyboard.press("Escape"); await page.waitForTimeout(400);
// text inventory of HUD panels
const txt = await page.evaluate(() => document.body.innerText);
console.log(txt.slice(0, 2500));
await browser.close();
