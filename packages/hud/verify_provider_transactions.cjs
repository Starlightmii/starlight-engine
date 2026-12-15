/* Provider acknowledgement and editor teardown regressions. All APIs are synthetic. */
const assert = require("node:assert/strict");
const {mkdtempSync, copyFileSync, symlinkSync, rmSync, writeFileSync} = require("node:fs");
const {tmpdir} = require("node:os");
const {join, resolve} = require("node:path");
const {spawn} = require("node:child_process");
const {createServer} = require("node:net");
const {once} = require("node:events");
const {chromium} = require("playwright");
const sleep = ms => new Promise(done => setTimeout(done, ms));
const clone = value => JSON.parse(JSON.stringify(value));
async function eventually(check, message, timeout=5000) {
 const deadline=Date.now()+timeout;
 while(Date.now()<deadline){if(await check())return;await sleep(30);}
 throw new Error(message);
}
function initial() {
 return {mode:"local",config:{router_url:"https://gateway.fixture.invalid/v1",local_url:"http://127.0.0.1:8081/v1",cloud_model:"cloud-original",local_model:"auto"},
 configured:{provider:"local",model:"observed-local-model",state:"configured"},
 providers:{
  local:{base_url:"http://127.0.0.1:8081/v1",model:"observed-local-model",configured_model:"auto",key_configured:false,state:"configured",last_test:null},
  cloud:{base_url:"https://gateway.fixture.invalid/v1",model:"cloud-original",key_configured:true,state:"untested",last_test:null}
 }};
}
(async()=>{
 const socket=createServer().listen(0,"127.0.0.1");await once(socket,"listening");
 const port=socket.address().port;await new Promise(done=>socket.close(done));
 const preview=mkdtempSync(join(tmpdir(),"starlight-provider-transactions-"));
 copyFileSync(join(__dirname,"server.mjs"),join(preview,"server.mjs"));
 symlinkSync(resolve(process.env.STARLIGHT_HUD_DIST || join(__dirname,"dist")),join(preview,"dist"));
 const child=spawn(process.execPath,[join(preview,"server.mjs")],{env:{...process.env,HOLO_PORT:String(port)},stdio:["ignore","ignore","inherit"]});
 const url="http://127.0.0.1:"+port, results=[];
 let browser;
 try {
  await eventually(async()=>{try{return (await fetch(url)).ok;}catch{return false;}},"Preview did not start");
  browser=await chromium.launch({headless:true,chromiumSandbox:true,args:["--enable-automation"],executablePath:process.env.CHROMIUM_PATH});
  const cdp=await browser.newBrowserCDPSession();
  const {arguments:args}=await cdp.send("Browser.getBrowserCommandLine");
  assert.ok(!args.some(arg=>["--no-sandbox","--disable-setuid-sandbox"].includes(arg)));
  for(const name of ["auto","ack","pending-provider","pending-voice","pending-provider-error","pending-voice-error"]) {
   const page=await browser.newPage({viewport:{width:1280,height:900},reducedMotion:"reduce"});
   page.setDefaultTimeout(7000);
   const saved=initial(), posts=[], tokens=new Set(), used=new Set(), errors=[];
   const voice={voice_loop:true,chat_speak:false,listen_all:false,llm_reasoning:false,asr_streaming:true,vad:{enabled:true},aec:{enabled:true},backchannel:{enabled:true},predict:false};
   let tokenCount=0,held=null;
   page.on("pageerror",error=>errors.push(error.message));
   await page.route("**/loop/**",async route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    if(req.method()==="POST") {
     const token=req.headers()["x-starlight-control"];
     assert.ok(tokens.has(token));assert.ok(!used.has(token));used.add(token);
     const body=req.postDataJSON();posts.push({path,body});
     if(name.startsWith("pending-")) {
      await new Promise(done=>{held=done;});
      held=null;
     }
     if(name.endsWith("-error"))return route.fulfill({status:503,json:{error:"Synthetic fixture request failed"}});
     if(path==="/loop/providers/config") {
      if(name!=="ack") {
       saved.mode=body.mode;
       saved.config[body.provider+"_model"]=body.model;
       saved.config[body.provider==="local"?"local_url":"router_url"]=body.base_url;
       Object.assign(saved.providers[body.provider],{base_url:body.base_url,configured_model:body.model});
       if(body.provider==="cloud")saved.providers.cloud.model=body.model;
      }
      return route.fulfill({json:{ok:true,settings:clone(saved)}});
     }
     if(path==="/loop/providers/test") {
      const test={ok:true,checked_at:1700000000,native_tools:true};
      saved.providers[body.provider].last_test=test;
      return route.fulfill({json:{ok:true,test,settings:clone(saved)}});
     }
     if(path==="/loop/config") {
      Object.assign(voice,body);
      return route.fulfill({json:{ok:true,status:"ok",persisted:true,changed:body}});
     }
     throw new Error("Unexpected fixture mutation "+path);
    }
    if(path==="/loop/permissions"){const token="fixture-control-"+(++tokenCount);tokens.add(token);return route.fulfill({json:{mode:"ask",label:"Ask every time",control_token:token}});}
    if(path==="/loop/providers")return route.fulfill({json:clone(saved)});
    if(path==="/loop/config")return route.fulfill({json:clone(voice)});
    if(path==="/loop/activity")return route.fulfill({json:{active:[],recent:[],counts:{},assistant:{},pending_approvals:[]}});
    if(path==="/loop/stats")return route.fulfill({json:{mic_muted:false,persona:"moonlight"}});
    if(path==="/loop/events")return route.fulfill({json:{events:[]}});
    return route.fulfill({status:404,json:{error:"Unknown fixture read"}});
   });
   await page.route("**/engine/**",route=>route.fulfill({json:{personas:{},services:{},entries:[],events:[]}}));
   await page.route("**/tts/**",route=>route.fulfill({json:{voices:[]}}));
   try {
    await page.goto(url+(name.startsWith("pending-")?"?simulate=1":""),{waitUntil:"domcontentloaded"});
    if(name.startsWith("pending-")) {
     await page.getByRole("button",{name:"settings drawer",exact:true}).click();
     await page.getByRole("dialog",{name:"SETTINGS",exact:true}).waitFor();
    }
    let panel=page.getByRole("region",{name:"Model and provider settings",exact:true});
    await panel.getByText("Loaded saved settings.",{exact:true}).waitFor();
    if(name==="auto") {
     await panel.locator("summary").click();
     await panel.getByLabel("Edit provider",{exact:true}).selectOption("local");
     assert.equal(await panel.getByLabel("Model ID",{exact:true}).inputValue(),"auto","Editor must use configured selector, not discovery");
     await panel.getByLabel("API base URL",{exact:true}).fill("http://127.0.0.1:8082/v1");
     await panel.getByRole("button",{name:"Save provider settings",exact:true}).click();
     await panel.getByText(/Saved\. Connection status/).waitFor();
     assert.equal(posts[0].body.model,"auto");
    } else if(name==="ack") {
     await panel.locator("summary").click();
     await panel.getByLabel("Model ID",{exact:true}).fill("requested-new-model");
     await panel.getByRole("button",{name:"Save provider settings",exact:true}).click();
     await eventually(async()=>!(await panel.getByRole("button",{name:"Refresh",exact:true}).isDisabled()),"Save did not finish");
     assert.match(await panel.innerText(),/different saved settings/,"Mismatched acknowledgement must be an error");
     assert.equal(await panel.getByLabel("Model ID",{exact:true}).inputValue(),"requested-new-model");
     await sleep(150);assert.equal(posts.length,1,"No mutation replay");
    } else {
     const isVoice=name.startsWith("pending-voice");
     if(isVoice)panel=page.getByRole("region",{name:"Voice settings",exact:true});
     await panel.locator("summary").click();
     if(isVoice)await panel.getByLabel("Voice assistant",{exact:true}).click();
     else await panel.getByRole("button",{name:"Test saved settings",exact:true}).click();
     await eventually(async()=>!!held,"Fixture did not receive mutation");
     await page.getByRole("button",{name:"close drawer",exact:true}).click();
     await page.getByRole("button",{name:"settings drawer",exact:true}).click();
     panel=page.getByRole("region",{name:isVoice?"Voice settings":"Model and provider settings",exact:true});
     await panel.waitFor();await panel.locator("summary").click();
     const action=isVoice?panel.getByLabel("Voice assistant",{exact:true}):panel.getByRole("button",{name:"Test saved settings",exact:true});
     assert.equal(await action.isDisabled(),true,"A reopened drawer must share the pending action");
     held();held=null;
     await eventually(async()=>!(await action.isDisabled()),"Pending action did not settle");
     assert.equal(posts.length,1);
     if(name.endsWith("-error")) {
      await panel.getByRole("alert").getByText("Synthetic fixture request failed",{exact:true}).waitFor();
      if(isVoice)assert.equal(await action.isChecked(),true);
     } else if(isVoice)assert.equal(await action.isChecked(),false);
     else assert.match(await panel.locator("dl").innerText(),/Test passed/);
    }
    assert.deepEqual(errors,[]);
    results.push({case:name,ok:true,mutations:posts.length});
   } catch(error) {
    results.push({case:name,ok:false,error:error.message,mutations:posts.length});
   } finally {
    if(held){held();held=null;await sleep(100);}
    await page.close();
   }
  }
  const receipt={ok:results.every(row=>row.ok),normal_sandbox:true,production_mutations:0,cases:results};
  if(process.env.STARLIGHT_RECEIPT)writeFileSync(process.env.STARLIGHT_RECEIPT,JSON.stringify(receipt,null,2)+"\n");
  console.log(JSON.stringify(receipt,null,2));
  if(!receipt.ok)process.exitCode=1;
 } finally {
  if(browser)await browser.close();
  if(child.exitCode===null)child.kill();
  rmSync(preview,{recursive:true,force:true});
 }
})().catch(error=>{console.error(error);process.exitCode=1;});
