/* Real Chromium, isolated HTTP fixtures, zero host command execution. */
const assert = require("node:assert/strict");
const { existsSync, mkdtempSync, copyFileSync, symlinkSync, rmSync } = require("node:fs");
const { tmpdir } = require("node:os");
const { join, resolve } = require("node:path");
const { spawn } = require("node:child_process");
const { createServer } = require("node:net");
const { once } = require("node:events");
const { chromium } = require("playwright");

(async () => {
  const socket = createServer().listen(0, "127.0.0.1");
  await once(socket, "listening");
  const port = socket.address().port;
  await new Promise((done) => socket.close(done));
  const preview = mkdtempSync(join(tmpdir(), "starlight-approval-ui-"));
  copyFileSync(join(__dirname, "server.mjs"), join(preview, "server.mjs"));
  symlinkSync(resolve(process.env.STARLIGHT_HUD_DIST || join(__dirname, "dist")), join(preview, "dist"));
  const child = spawn(process.execPath, [join(preview, "server.mjs")], {
    env: {...process.env, HOLO_PORT:String(port)}, stdio:["ignore","ignore","inherit"],
  });
  let browser;
  try {
    const url = "http://127.0.0.1:" + port;
    for (let attempt=0; attempt<60; attempt++) {
      try { if ((await fetch(url)).ok) break; } catch {}
      await new Promise(done=>setTimeout(done,100));
    }
    browser = await chromium.launch({headless:true,chromiumSandbox:true,
      executablePath:process.env.CHROMIUM_PATH || (existsSync("/usr/bin/chromium") ? "/usr/bin/chromium" : undefined)});
    const page = await browser.newPage({viewport:{width:1280,height:900},reducedMotion:"reduce"});
    const errors = [];
    page.on("pageerror",error=>errors.push(error.message));
    let selected = "ask";
    let token = "fixture-control-token-one";
    let failure = false;
    const commands = [
      {id:"012345abcdef",command:"printf '<unchanged & exact>'",cwd:"/tmp/approval fixture",created:100,
       expires:Date.now()/1000+600,argv:["bash","-c","printf '<unchanged & exact>'"],cwd_identity:{device:4,inode:6}},
      {id:"abcdef012345",command:"exit 7",cwd:"/tmp/second",created:101,
       expires:Date.now()/1000+600,argv:["bash","-c","exit 7"],cwd_identity:{device:4,inode:7}},
    ];
    const writes = [], decisions = [];
    await page.route("**/loop/**",async route=>{
      const path = new URL(route.request().url()).pathname;
      const headers = route.request().headers();
      if (path==="/loop/permissions") return route.fulfill({json:{
        mode:selected,label:selected==="system"?"Full system access · all approved":"Ask every time",
        full_system:selected==="system",approval_required:selected!=="system",control_token:token,
      }});
      if (path==="/loop/activity") return route.fulfill({json:{
        active:[],recent:[],counts:{},provider:{provider:"local"},assistant:{},
        pending_approvals:commands.map(({id,expires})=>({id,expires})),
      }});
      if (path==="/loop/stats") return route.fulfill({json:{}});
      if (path==="/loop/providers") return route.fulfill({status:503,json:{error:"Provider fixture intentionally unavailable"}});
      if (path==="/loop/config" && route.request().method()==="GET") return route.fulfill({json:{voice_loop:true,chat_speak:false}});
      if (path==="/loop/config") {
        writes.push(route.request().postDataJSON());
        assert.equal(headers["x-starlight-control"],token);
        if (failure) return route.fulfill({status:503,json:{error:"Setting not saved"}});
        selected=writes.at(-1).execution_access;
        return route.fulfill({json:{ok:true,status:"ok",persisted:true,changed:{execution_access:selected}}});
      }
      if (path==="/loop/approvals") {
        assert.equal(headers["x-starlight-control"],token);
        return route.fulfill({json:{pending:commands}});
      }
      if (path==="/loop/approvals/decision") {
        assert.equal(headers["x-starlight-control"],token);
        const body=route.request().postDataJSON();
        decisions.push(body);
        const index=commands.findIndex(item=>item.id===body.item.id);
        assert.deepEqual(body.item,commands[index],"Approve must send exactly the record the user saw");
        commands.splice(index,1);
        return route.fulfill({json:{ok:true,receipt:{
          id:body.item.id,status:body.approve?"failed":"cancelled",returncode:body.approve?7:null,
        }}});
      }
      throw new Error("Unexpected engine request "+path);
    });
    await page.route("**/tts/voices",route=>route.fulfill({json:{voices:[]}}));
    await page.goto(url);
    const full=page.getByRole("button",{name:"Full system access · all approved",exact:true});
    const ask=page.getByRole("button",{name:"Ask",exact:true});
    await full.waitFor();
    await page.waitForFunction(()=>!document.querySelector('[aria-label="Approval mode"] button')?.disabled);
    assert.equal(writes.length,0,"Opening controls must not change permissions");
    token = "fixture-rotated-before-save";
    await full.click();
    await page.getByText("Saved: Full system access · all approved.",{exact:false}).waitFor();
    assert.equal(selected,"system");
    assert.deepEqual(writes,[{execution_access:"system"}]);
    assert.equal(decisions.length,0,"Changing mode must not execute older proposals");
    await page.reload();
    await page.waitForFunction(()=>document.querySelector('[aria-label="Approval mode"] button[aria-pressed="true"]')?.textContent.includes("Full"));
    await ask.click();
    await page.getByText("Saved: Ask every time.",{exact:false}).waitFor();
    await page.getByRole("button",{name:"Review pending (2)",exact:true}).click();
    await page.getByText("printf '<unchanged & exact>'",{exact:true}).waitFor();
    assert.equal(decisions.length,0);
    token = "fixture-rotated-before-review";
    await page.getByRole("button",{name:"Reject",exact:true}).first().click();
    await page.getByText("rejected; command was not executed.",{exact:false}).waitFor();
    assert.equal(decisions[0].approve,false);
    await page.getByRole("button",{name:"Approve and run",exact:true}).click();
    await page.getByText("failed · exit 7.",{exact:false}).waitFor();
    assert.equal(decisions[1].approve,true);
    assert.equal(await page.getByText("executed successfully",{exact:false}).count(),0);
    failure=true;
    await full.click();
    await page.getByText("Setting not saved",{exact:false}).waitFor();
    await page.waitForTimeout(300);
    assert.equal(writes.length,3,"Failed writes must not retry automatically");
    assert.equal(selected,"ask");
    await page.setViewportSize({width:385,height:820});
    assert.equal(await page.locator(".mission-root").evaluate(node=>node.scrollWidth>node.clientWidth),false);
    assert.deepEqual(errors,[]);
    console.log("APPROVAL UI PASS · explicit persistent modes, protected requests, exact displayed review, reject, real failure receipt, no automatic replay, mobile layout");
  } finally {
    await browser?.close().catch(()=>{});
    if (child.exitCode===null) child.kill();
    rmSync(preview,{recursive:true,force:true});
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
