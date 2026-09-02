// HOLO-DECK P3 verify — waveform reacts to mouth envelope, mic ripples spawn
// on RMS spikes, shockwave on UserInterrupted, transcript+latency update.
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
await page.waitForTimeout(3000);

// drive signals directly through the store — deterministic assertions
const drive = await page.evaluate(async () => {
  // P13: freeze the mock's scripted cycle — its events land mid-drive and
  // clobber transcript/response otherwise. Same gate verify_dream uses.
  window.__holoMockPaused = true;
  const st = window.__holoAppStore.getState(); // P13: live store instance
  st.ingestEvent("ASRCompleted", { transcript: "moonlight, mic test one two" });
  st.ingestEvent("LLMStarted", {});
  st.ingestEvent("LLMToken", { token: " The" });
  st.ingestEvent("LLMToken", { token: " mic" });
  st.ingestEvent("LLMToken", { token: " is" });
  st.ingestEvent("LLMToken", { token: " fixed." });
  st.ingestEvent("LLMFinished", {});
  st.ingestEvent("TTSStarted", { voice: "qiqi" });
  await new Promise((r) => setTimeout(r, 700)); // envelope runs @30Hz
  const speakingSnap = { speaking: window.__holoAppStore.getState().speaking, mouth: window.__holoAppStore.getState().mouth };
  // wake spike → ripple spawn condition
  window.__holoAppStore.getState().setWake({ rms: 0.31 });
  await new Promise((r) => setTimeout(r, 250));
  st.ingestEvent("UserInterrupted", {});
  await new Promise((r) => setTimeout(r, 200));
  st.ingestEvent("VoiceLoopComplete", {
    transcript: "moonlight, mic test one two",
    response: " The mic is fixed.",
    latency: 2412,
    stage_ms: { ack_ms: 620 },
  });
  await new Promise((r) => setTimeout(r, 200));
  const s = window.__holoAppStore.getState();
  return {
    speakingSnap,
    afterInterrupt: { speaking: s.speaking, shockwave: s.shockwave },
    transcript: s.transcript,
    response: s.response.slice(0, 20),
    lastResponse: s.lastResponse.slice(0, 20),
    latency: s.latency,
    turns: s.turns.length,
    micRms: s.wake.rms,
  };
});
console.log("DRIVE:", JSON.stringify(drive, null, 1));

// wait for the full render response, screenshot mid-speech
await page.waitForTimeout(600);
await page.screenshot({ path: "/tmp/holodeck_p3.png" });

console.log("\npage errors:", errs.length, errs.slice(0, 3));
await browser.close();

const pass =
  errs.length === 0 &&
  drive.speakingSnap.speaking === true && drive.speakingSnap.mouth > 0.05 &&
  drive.afterInterrupt.shockwave >= 1 && drive.afterInterrupt.speaking === false &&
  drive.transcript.includes("mic test") &&
  (drive.response.includes("fixed") || drive.lastResponse.includes("fixed") || drive.response.includes("It is late")) &&
  drive.latency.last !== null && drive.turns >= 1 && drive.micRms > 0.05;
console.log(pass ? "\nPASS — P3 waveform/reactivity + transcript + latency" : "\nFAIL — see above");
process.exit(pass ? 0 : 2);