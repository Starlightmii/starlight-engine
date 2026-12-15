/* Starlight's production HUD against real Chromium. A temporary loopback
 * server is closed in finally; no systemd or running voice process is changed.
 * npm run build && node verify_mission.cjs [--live] [--live-chat]
 */
const assert = require("node:assert/strict");
const { existsSync, mkdtempSync, copyFileSync, symlinkSync, rmSync } = require("node:fs");
const { tmpdir } = require("node:os");
const { join, resolve } = require("node:path");
const { spawn } = require("node:child_process");
const { createServer } = require("node:net");
const { once } = require("node:events");
const { chromium } = require("playwright");

const live = process.argv.includes("--live") || process.argv.includes("--live-chat");
const liveChat = process.argv.includes("--live-chat");
const pause = (ms) => new Promise((r) => setTimeout(r, ms));
const timeout = 20000;

async function port() {
  const s = createServer();
  s.listen(0, "127.0.0.1");
  await once(s, "listening");
  const chosen = s.address().port;
  await new Promise((resolve, reject) => s.close((err) => err ? reject(err) : resolve()));
  return chosen;
}

async function untilReady(url, child) {
  for (let i = 0; i < 60; i++) {
    if (child.exitCode !== null) throw new Error("HUD preview exited with " + child.exitCode);
    try { if ((await fetch(url, {signal: AbortSignal.timeout(1000)})).ok) return; } catch {}
    await pause(100);
  }
  throw new Error("HUD did not serve its built entry point");
}

(async () => {
  const p = await port();
  const url = "http://127.0.0.1:" + p;
  const preview = process.env.STARLIGHT_HUD_DIST ? mkdtempSync(join(tmpdir(), "starlight-mission-ui-")) : null;
  if (preview) {
    copyFileSync(join(__dirname, "server.mjs"), join(preview, "server.mjs"));
    symlinkSync(resolve(process.env.STARLIGHT_HUD_DIST), join(preview, "dist"));
  }
  const child = spawn(process.execPath, [preview ? join(preview, "server.mjs") : "server.mjs"], {
    cwd: __dirname, env: {...process.env, HOLO_PORT: String(p)}, stdio: ["ignore", "ignore", "inherit"],
  });
  let browser;
  let releaseGateCleanup = () => {};
  try {
    await untilReady(url, child);
    const executablePath = process.env.CHROMIUM_PATH || (existsSync("/usr/bin/chromium") ? "/usr/bin/chromium" : undefined);
    browser = await chromium.launch({ headless: true, chromiumSandbox: true, executablePath, timeout });
    const context = await browser.newContext({ viewport: { width: 1260, height: 820 }, reducedMotion: "reduce" });
    const page = await context.newPage();
    const errors = [];
    const posts = [];
    let disconnected = false, httpFailure = false;
    let releaseFirst;
    const firstReply = new Promise((resolve) => { releaseFirst = resolve; });
    releaseGateCleanup = releaseFirst;
    page.on("pageerror", (error) => errors.push(error.message));
    if (!live) {
      const timestamp = Date.now() / 1000;
      await page.route("**/loop/activity", (route) => disconnected ? route.abort() : route.fulfill({
        json: {
          at: timestamp, active: [], recent: [
            {id:"1",time:timestamp,at:timestamp,phase:"task",status:"completed",label:"Task finished",ms:612},
            {id:"1",time:timestamp,at:timestamp,phase:"tool",status:"completed",label:"Find installed app",ms:25},
          ], counts:{tasks:3,tools:5}, provider:{provider:"local",model:"local-fixture",agent_mode:"universal"},
          desktop:{connected:true}, assistant:{sleeping:false,wake_listener:false},
          pending_approvals:[{id:"abcdef123456",expires:timestamp+500}],
        },
      }));
      await page.route("**/loop/providers", route=>route.fulfill({status:503,json:{error:"Provider fixture intentionally unavailable"}}));
      await page.route("**/loop/config", route=>route.fulfill({json:{voice_loop:true,chat_speak:false}}));
      await page.route("**/loop/permissions", (route) => route.fulfill({json:{
        mode:"ask",label:"Ask every time",control_token:"mission-fixture-control-token",
      }}));
      await page.route("**/loop/stats", (route) => route.fulfill({json:{mic_muted:false,persona:"moonlight"}}));
      await page.route("**/loop/events", (route) => route.fulfill({json:{events:[
        {event:"VoiceLoopComplete",timestamp,data:{transcript:"An actual microphone turn",response:"Audio reply"}},
        {event:"VoiceLoopComplete",timestamp,data:{transcript:"Typed text must not duplicate",text_input:true}},
      ]}}));
      await page.route("**/tts/voices", (route) => route.fulfill({json:{
        voices:["moonlight","zero_two"],loaded:["moonlight"], personas:{moonlight:{display:"Moonlight"},zero_two:{display:"Zero Two"}},
      }}));
      await page.route("**/loop/chat", async (route) => {
        posts.push(route.request().postDataJSON());
        if (posts.length === 1) await firstReply;
        return httpFailure ? route.fulfill({status:503,json:{error:"Model unavailable during fixture"}})
          : route.fulfill({json:{status:"ok",persona:"zero_two",response:"Desktop activity is available."}});
      });
    }
    await page.goto(url, { waitUntil:"domcontentloaded", timeout });
    await page.getByText("Engine online", {exact:true}).waitFor({timeout});
    assert.equal(await page.locator("canvas").count(), 0, "Mission Control must work without WebGL");
    await page.getByRole("heading", {name:"Conversation",exact:true}).waitFor({timeout});
    await page.getByRole("heading", {name:"Installed voices",exact:true}).waitFor({timeout});
    if (live && liveChat) {
      await page.getByRole("textbox", {name:"Message the assistant"}).fill("Give a short greeting. Do not run any tools.");
      await page.getByRole("button", {name:"Send"}).click();
      await page.locator(".mission-reply:not(.mission-pending)").waitFor({timeout:120000});
      const result = (await page.locator(".mission-reply:not(.mission-pending)").textContent()).trim();
      assert.ok(result.length > 2);
      assert.equal(await page.getByRole("checkbox",{name:"Speak replies"}).isChecked(),false);
    } else if (!live) {
      await page.getByRole("button",{name:"Review pending (1)",exact:true}).waitFor({timeout});
      assert.equal(await page.getByTestId("mission-core-mode").textContent(),"Review needed");
      const composer = page.getByRole("textbox",{name:"Message the assistant"});
      await page.keyboard.press("Tab");
      assert.equal(await page.evaluate(() => document.activeElement?.textContent), "Skip to composer");
      await page.keyboard.press("Enter");
      assert.equal(await composer.evaluate((node) => node === document.activeElement), true,
        "Skip to composer must focus the editable prompt, not just scroll");
      await page.getByRole("button",{name:"Voice log",exact:true}).click();
      await page.getByText("An actual microphone turn").waitFor({timeout});
      assert.equal(await page.getByText("Typed text must not duplicate").count(),0);
      await page.getByRole("button",{name:"Hide voice log",exact:true}).click();

      await page.getByRole("button",{name:"Tools",exact:true}).click();
      await page.getByText("Find installed app",{exact:true}).waitFor({timeout});
      assert.equal(await page.getByText("Task finished",{exact:true}).count(),0);
      await page.getByRole("button",{name:"Zero Two",exact:true}).click();
      await page.getByRole("heading",{name:"Zero Two.",exact:true}).waitFor({timeout});
      await page.getByRole("button",{name:"Find VLC"}).click();
      await composer.press("Enter");
      await page.getByText("Waiting for the engine reply…").waitFor({timeout});
      assert.equal(await page.getByTestId("mission-core-mode").textContent(),"Working");
      await composer.fill("draft while the first turn is pending");
      await composer.press("Enter");
      assert.equal(await composer.inputValue(),"draft while the first turn is pending");
      assert.equal(await page.getByRole("button",{name:"Working…"}).isEnabled(),false);
      releaseFirst();
      await page.getByText("Desktop activity is available.").waitFor({timeout});
      assert.equal(posts.length,1,"Enter during an in-flight turn must not queue another request");
      assert.deepEqual(posts[0],{text:"Find VLC in the installed desktop apps. Do not open it.",persona:"zero_two",speak:false,wait:true});

      await page.getByRole("checkbox",{name:"Speak replies"}).check();
      httpFailure = true;
      await composer.fill("test failed reply");
      await composer.press("End");
      await composer.press("Shift+Enter");
      assert.equal(await composer.inputValue(),"test failed reply\n");
      await composer.press("Enter");
      await page.getByText("Model unavailable during fixture",{exact:true}).waitFor({timeout});
      assert.equal(posts.length,2,"No automatic retries");
      assert.equal(posts[1].speak,true);

      disconnected = true;
      await page.getByText("Engine offline",{exact:true}).waitFor({timeout});
      assert.equal(await page.getByTestId("mission-core-mode").textContent(),"Offline");
      await page.getByText("Showing the last confirmed state.",{exact:false}).waitFor({timeout});
      await page.getByRole("textbox",{name:"Message the assistant"}).fill("not sent while offline");
      assert.equal(await page.getByRole("button",{name:"Send"}).isEnabled(),false);
      disconnected = false;
      await page.getByText("Engine online",{exact:true}).waitFor({timeout});
      assert.equal(posts.length,2,"No queued command replay after reconnect");
    }
    await page.setViewportSize({width:385,height:820});
    assert.equal(await page.locator(".mission-root").evaluate(x=>x.scrollWidth>x.clientWidth),false,"No narrow-screen horizontal scroll");
    assert.equal(await page.getByRole("link",{name:"Hologram"}).getAttribute("href"),"?view=holo");
    assert.deepEqual(errors,[]);
    console.log("MISSION PASS · " + (live ? "live production proxy + engine telemetry" + (liveChat ? " + typed reply" : "") :
      "production entry, headless 2D, personas, telemetry/filter, microphone log, review, request/error/recovery, mobile layout"));
  } finally {
    releaseGateCleanup();
    await browser?.close().catch(()=>{});
    if (child.exitCode === null) child.kill();
    if (preview) rmSync(preview,{recursive:true,force:true});
  }
})().catch((error)=>{ console.error(error); process.exitCode=1; });
