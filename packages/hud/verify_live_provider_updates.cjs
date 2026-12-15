/* Live provider synchronization in a real Chrome renderer; all API routes are fixtures. */
const assert = require("node:assert/strict");
const {mkdtempSync, copyFileSync, symlinkSync, rmSync} = require("node:fs");
const {tmpdir} = require("node:os");
const {join, resolve} = require("node:path");
const {spawn} = require("node:child_process");
const {createServer} = require("node:net");
const {once} = require("node:events");
const {chromium} = require("playwright");
const sleep = ms => new Promise(done => setTimeout(done, ms));
const clone = value => JSON.parse(JSON.stringify(value));

async function eventually(check, message, timeout = 12000) {
  const deadline = Date.now() + timeout;
  let last;
  while (Date.now() < deadline) {
    try { if (await check()) return; } catch (error) { last = error; }
    await sleep(75);
  }
  throw new Error(message + (last ? ": " + last.message : ""));
}

(async () => {
  const socket = createServer().listen(0, "127.0.0.1");
  await once(socket, "listening");
  const port = socket.address().port;
  await new Promise(done => socket.close(done));
  const preview = mkdtempSync(join(tmpdir(), "starlight-live-provider-fixture-"));
  copyFileSync(join(__dirname, "server.mjs"), join(preview, "server.mjs"));
  symlinkSync(resolve(process.env.STARLIGHT_HUD_DIST || join(__dirname, "dist")), join(preview, "dist"));
  const child = spawn(process.execPath, [join(preview, "server.mjs")], {
    env: {...process.env, HOLO_PORT: String(port)}, stdio: ["ignore", "ignore", "inherit"]});
  let browser, held;
  try {
    const url = "http://127.0.0.1:" + port;
    await eventually(async () => { try { return (await fetch(url)).ok; } catch { return false; } }, "fixture server did not start");
    browser = await chromium.launch({headless: true, chromiumSandbox: true, executablePath: process.env.CHROMIUM_PATH});
    const page = await browser.newPage({viewport: {width: 1280, height: 1000}, reducedMotion: "reduce"});
    page.setDefaultTimeout(10000);
    const errors = [], unexpected = [], posts = [], tokens = new Set(), used = new Set();
    let providerReads = 0, navigationCount = 0, tokenCount = 0;
    let disconnected = false, activityDisconnected = false, holdNext = false, oneShot = null;
    const state = {
      instance: "fixture-engine-A", sequence: 0, mode: "local", localModel: "local-initial-loaded", cloudModel: "cloud-initial",
      keyConfigured: true, test: null, tasks: [], lastRequest: null,
      localURL: "http://127.0.0.1:8081/v1", cloudURL: "https://gateway.fixture.invalid/v1"
    };
    const snapshot = () => {
      const which = state.mode === "local" ? "local" : "cloud";
      const active = {mode: state.mode, provider: which, model: which === "local" ? state.localModel : state.cloudModel,
        valid: true, workspace: "host", execution_access: "system", state: "configured"};
      return {
        mode: state.mode,
        config: {router_url: state.cloudURL, local_url: state.localURL, cloud_model: state.cloudModel, local_model: "auto"},
        configured: active, active,
        providers: {
          local: {provider: "local", base_url: state.localURL, model: state.localModel, configured_model: "auto", key_configured: false, state: "ready", last_test: null},
          cloud: {provider: "cloud", base_url: state.cloudURL, model: state.cloudModel, key_configured: state.keyConfigured,
            state: state.test ? (state.test.ok ? "ready" : "error") : "untested", last_test: state.test}
        },
        last_request: state.lastRequest, running_tasks: clone(state.tasks),
        telemetry: {instance_id: state.instance, generated_at: new Date().toISOString(), sequence: ++state.sequence}
      };
    };
    const voice = {voice_loop: true, chat_speak: false, listen_all: false, llm_reasoning: false,
      asr_streaming: true, vad: {enabled: true}, aec: {enabled: true}, backchannel: {enabled: true}, predict: false};
    page.on("pageerror", error => errors.push(error.message));
    page.on("framenavigated", frame => { if (frame === page.mainFrame()) navigationCount++; });
    await page.route("**/loop/**", async route => {
      const request = route.request(), path = new URL(request.url()).pathname;
      if (request.method() === "POST") {
        const token = request.headers()["x-starlight-control"];
        assert.ok(tokens.has(token), "save must use a local control token");
        assert.ok(!used.has(token), "each explicit write must obtain a fresh token");
        used.add(token);
        const body = request.postDataJSON();
        posts.push({path, body});
        if (path !== "/loop/providers/config") {
          unexpected.push(path); return route.fulfill({status: 400, json: {error: "Unexpected fixture mutation"}});
        }
        assert.equal(body.provider, "cloud");
        state.mode = body.mode; state.cloudURL = body.base_url; state.cloudModel = body.model; state.test = null;
        if (body.api_key) state.keyConfigured = true;
        if (body.clear_key) state.keyConfigured = false;
        return route.fulfill({json: {ok: true, changed: ["mode", "cloud.model"], settings: snapshot()}});
      }
      if (path === "/loop/providers") {
        providerReads++;
        if (disconnected) return route.abort("connectionrefused");
        if (oneShot) { const value = oneShot; oneShot = null; return route.fulfill({json: value}); }
        const value = snapshot();
        if (holdNext) {
          holdNext = false;
          let release, finish;
          const released = new Promise(done => { release = done; });
          const finished = new Promise(done => { finish = done; });
          held = {value, release: async () => {release(); await finished;}};
          await released;
          try { await route.fulfill({json: value}); }
          catch (error) {
            // Aborting the older GET when a mutation begins is a valid protection.
            if (!/closed|cancel|abort|invalid interception/i.test(error.message)) errors.push(error.message);
          } finally { finish(); }
          return;
        }
        return route.fulfill({json: value});
      }
      if (path === "/loop/permissions") {
        const token = "fixture-control-" + state.instance + "-" + (++tokenCount); tokens.add(token);
        return route.fulfill({json: {mode: "ask", label: "Ask every time", pending_count: 0, control_token: token}});
      }
      if (path === "/loop/config") return route.fulfill({json: voice});
      if (path === "/loop/activity") {
        if (activityDisconnected) return route.abort("connectionrefused");
        return route.fulfill({json: {active: clone(state.tasks), recent: [], counts: {}, desktop: {connected: true},
          provider: {provider: "local", model: "legacy-activity-model-must-not-win", agent_mode: "universal"}, assistant: {}, pending_approvals: []}});
      }
      if (path === "/loop/stats") return route.fulfill({json: {mic_muted: false, persona: "moonlight", model: "legacy-stats-model-must-not-win"}});
      if (path === "/loop/events") return route.fulfill({json: {events: []}});
      unexpected.push(path); return route.fulfill({status: 404, json: {error: "Unexpected fixture route"}});
    });
    await page.route("**/tts/voices", route => route.fulfill({json: {voices: []}}));
    await page.goto(url, {waitUntil: "domcontentloaded"});
    const panel = page.getByRole("region", {name: "Model and provider settings", exact: true});
    const status = panel.getByTestId("provider-feed-status");
    const card = page.getByTestId("configured-model-card");
    const field = label => panel.locator("dl").getByText(label, {exact: true}).locator("xpath=following-sibling::dd[1]").innerText();
    const expectModel = async model => {
      await eventually(async () => (await field("Configured model")) === model, "configured summary did not update to " + model);
      await eventually(async () => (await card.innerText()).includes(model), "dashboard model card did not update to " + model);
    };
    const expectLive = async () => eventually(async () => /^\s*Live\b/.test(await status.innerText()), "provider feed did not become Live");
    const traceModels = async () => page.evaluate(() => {
      window.__providerAuditObserver?.disconnect();
      window.__providerAuditModels = [];
      const root = document.querySelector('[aria-label="Model and provider settings"]');
      const record = () => {
        const term = [...root.querySelectorAll("dt")].find(node => node.textContent.trim() === "Configured model");
        const value = term?.nextElementSibling?.textContent.trim();
        if (value && window.__providerAuditModels.at(-1) !== value) window.__providerAuditModels.push(value);
      };
      record();
      window.__providerAuditObserver = new MutationObserver(record);
      window.__providerAuditObserver.observe(root, {subtree: true, childList: true, characterData: true});
    });

    await expectLive(); await expectModel("local-initial-loaded");
    assert.equal(posts.length, 0, "mounting/polling must not mutate settings or call a model");
    await panel.locator("summary").click();

    // Simulate a CLI or another tab saving cloud settings while this page stays open.
    state.mode = "omni"; state.cloudModel = "cloud-external-B"; state.keyConfigured = false;
    state.test = {ok: true, reachable: true, native_tools: true, checked_at: new Date().toISOString(), message: "External connection test passed."};
    await expectModel("cloud-external-B"); await expectLive();
    assert.equal(await field("Requested mode"), "Cloud");
    assert.equal(await field("Cloud API key"), "Not set");
    assert.match(await field("Connection"), /Test passed/);
    assert.notEqual(await field("Last check"), "Never");
    assert.equal(await panel.getByLabel("Model ID", {exact: true}).inputValue(), "cloud-external-B", "pristine draft should follow external saved settings");

    // A later background update must not erase unsaved user input.
    await panel.getByLabel("Requested mode", {exact: true}).selectOption("both");
    await panel.getByLabel("Model ID", {exact: true}).fill("draft-model-kept");
    await panel.getByLabel("Replace API key", {exact: true}).fill("fixture-unsaved-key");
    state.mode = "local"; state.localModel = "local-external-C"; state.cloudModel = "cloud-external-C";
    state.test = {ok: false, reachable: false, native_tools: false, checked_at: new Date().toISOString(),
      error: {code: "authentication_failed", message: "Endpoint rejected authentication."}};
    state.tasks = [{id: "existing-task", provider: "local", model: "old-local-frozen-task", display_model: "old-local-frozen-task", status: "running", label: "Existing task", phase: "tool", updated: Date.now() / 1000}];
    await expectModel("local-external-C");
    await panel.getByText("Settings changed elsewhere; your draft is kept.", {exact: true}).waitFor();
    assert.equal(await panel.getByLabel("Requested mode", {exact: true}).inputValue(), "both");
    assert.equal(await panel.getByLabel("Model ID", {exact: true}).inputValue(), "draft-model-kept");
    assert.equal(await panel.getByLabel("Replace API key", {exact: true}).inputValue(), "fixture-unsaved-key");
    assert.match(await field("Connection"), /Endpoint rejected authentication\./, "structured saved-test errors must remain readable");
    assert.equal(await panel.getByRole("button", {name: "Test saved settings", exact: true}).isDisabled(), true);
    const running = page.getByTestId("running-model-card");
    await eventually(async () => (await running.innerText()).includes("old-local-frozen-task"), "running task model must remain separately visible");
    assert.ok(!(await page.locator("body").innerText()).includes("fixture-unsaved-key"));

    // Capture an older GET, restart the fixture engine, and save newer settings.
    holdNext = true;
    await eventually(() => !!held, "no background provider poll was captured");
    const oldRead = held, oldModel = oldRead.value.active.model;
    state.instance = "fixture-engine-B"; state.sequence = 0;
    await panel.getByLabel("Requested mode", {exact: true}).selectOption("omni");
    await panel.getByLabel("Model ID", {exact: true}).fill("cloud-save-wins");
    const save = panel.getByRole("button", {name: "Save provider settings", exact: true});
    assert.equal(await save.isEnabled(), true, "a background read must not block an explicit save");
    await save.click(); await expectModel("cloud-save-wins");
    assert.equal(posts.length, 1); assert.equal(posts[0].path, "/loop/providers/config");
    assert.equal(posts[0].body.api_key, "fixture-unsaved-key");
    assert.equal(await panel.getByLabel("Replace API key", {exact: true}).inputValue(), "");
    await traceModels();
    await oldRead.release(); held = null; await sleep(300);
    assert.equal(await field("Configured model"), "cloud-save-wins");
    assert.ok(!(await page.evaluate(() => window.__providerAuditModels)).includes(oldModel), "a delayed pre-save GET temporarily reverted the saved model");

    // Same-instance snapshots may arrive out of order; lower sequence must lose.
    const oldSequence = snapshot(); oldSequence.telemetry.sequence = 0;
    oldSequence.active.model = oldSequence.configured.model = "out-of-order-model-must-not-win";
    oldSequence.config.cloud_model = "out-of-order-model-must-not-win";
    oldSequence.providers.cloud.model = "out-of-order-model-must-not-win";
    oneShot = oldSequence; const readsBefore = providerReads;
    await traceModels();
    await eventually(() => providerReads > readsBefore && oneShot === null, "out-of-order response was not delivered");
    await sleep(200);
    assert.equal(await field("Configured model"), "cloud-save-wins");
    assert.ok(!(await page.evaluate(() => window.__providerAuditModels)).includes("out-of-order-model-must-not-win"));

    // A genuinely new process can start its sequence over and remove finished tasks.
    state.instance = "fixture-engine-C"; state.sequence = 0; state.cloudModel = "cloud-after-restart"; state.tasks = [];
    await expectModel("cloud-after-restart"); await expectLive();
    await eventually(async () => !(await running.count()) || !(await running.innerText()).includes("old-local-frozen-task"), "finished old task stayed visible after a new runtime snapshot");

    // Retain last confirmed values only with an explicit disconnected/stale label.
    disconnected = true;
    await eventually(async () => /^\s*Disconnected\b/.test(await status.innerText()), "disconnect was not surfaced");
    await card.getByRole("heading", {name: "Last confirmed model · stale", exact: true}).waitFor();
    assert.ok((await card.innerText()).includes("cloud-after-restart"));
    assert.ok(!/^\s*Live\b/.test(await status.innerText()));
    const mutationsBeforeRecovery = posts.length;
    state.cloudModel = "cloud-after-reconnect"; disconnected = false;
    await expectModel("cloud-after-reconnect"); await expectLive();
    await card.getByRole("heading", {name: "Configured model · next turn", exact: true}).waitFor();
    assert.equal(posts.length, mutationsBeforeRecovery, "reconnection must not replay saves or model tests");

    // Desktop/activity freshness is independent of a healthy provider feed.
    const desktop = page.getByTestId("desktop-status-card");
    await desktop.getByRole("heading", {name: "Desktop", exact: true}).waitFor();
    assert.equal(await desktop.locator("p").innerText(), "Connected");
    activityDisconnected = true;
    await desktop.getByRole("heading", {name: "Desktop · last confirmed state is stale", exact: true}).waitFor();
    assert.equal(await desktop.locator("p").innerText(), "Connected", "cached desktop observation must stay explicitly stale");
    await expectLive();
    await card.getByRole("heading", {name: "Configured model · next turn", exact: true}).waitFor();
    activityDisconnected = false;
    await desktop.getByRole("heading", {name: "Desktop", exact: true}).waitFor();
    assert.equal(posts.length, mutationsBeforeRecovery, "activity recovery must not replay saves or tests");
    assert.equal(navigationCount, 1, "live changes must not require a full page reload");
    assert.deepEqual(unexpected, []); assert.deepEqual(errors, []);
    console.log("LIVE PROVIDER UI PASS · external updates, dirty drafts, running model separation, delayed GET/save race, sequence ordering, runtime restart, independent provider/desktop stale labels, recovery without replay");
  } finally {
    if (held) await held.release().catch(() => {});
    if (browser) await browser.close();
    if (child.exitCode === null) child.kill();
    rmSync(preview, {recursive: true, force: true});
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
