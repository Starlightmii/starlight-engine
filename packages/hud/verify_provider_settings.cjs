/* Real normal-sandbox Chrome; every engine route is an isolated fixture. */
const assert=require("node:assert/strict");
const {mkdtempSync,copyFileSync,symlinkSync,rmSync}=require("node:fs");
const {tmpdir}=require("node:os");
const {join,resolve}=require("node:path");
const {spawn}=require("node:child_process");
const {createServer}=require("node:net");
const {once}=require("node:events");
const {chromium}=require("playwright");
const sleep=ms=>new Promise(done=>setTimeout(done,ms));
(async()=>{
 const socket=createServer().listen(0,"127.0.0.1");await once(socket,"listening");
 const port=socket.address().port;await new Promise(done=>socket.close(done));
 const preview=mkdtempSync(join(tmpdir(),"starlight-provider-ui-"));
 copyFileSync(join(__dirname,"server.mjs"),join(preview,"server.mjs"));
 symlinkSync(resolve(process.env.STARLIGHT_HUD_DIST || join(__dirname,"dist")),join(preview,"dist"));
 const child=spawn(process.execPath,[join(preview,"server.mjs")],{env:{...process.env,HOLO_PORT:String(port)},stdio:["ignore","ignore","inherit"]});
 let browser;
 try{
  const url="http://127.0.0.1:"+port;
  for(let i=0;i<60;i++){try{if((await fetch(url)).ok)break;}catch{}await sleep(100);}
  browser=await chromium.launch({headless:true,chromiumSandbox:true,executablePath:process.env.CHROMIUM_PATH});
  const page=await browser.newPage({viewport:{width:1280,height:900},reducedMotion:"reduce"});
  const errors=[],unexpected=[],posts=[],tokens=new Set(),used=new Set();
  page.on("pageerror",e=>errors.push(e.message));
  let count=0,failSave=false,failToggle=false;
  const saved={
   mode:"local",config:{router_url:"https://gateway.example/v1",local_url:"http://127.0.0.1:8081/v1",cloud_model:"cloud-original",local_model:"auto"},
   active:{provider:"local",model:"detected-local",state:"configured"},
   providers:{
    local:{base_url:"http://127.0.0.1:8081/v1",model:"auto",key_configured:false,state:"configured",last_test:null},
    cloud:{base_url:"https://gateway.example/v1",model:"cloud-original",key_configured:true,state:"configured",last_test:null,api_key:"unexpected-secret-field"}
   }
  };
  const voice={voice_loop:true,chat_speak:false,listen_all:false,llm_reasoning:false,asr_streaming:true,vad:{enabled:true},aec:{enabled:true},backchannel:{enabled:true},predict:false};
  await page.route("**/loop/**",async route=>{
   const req=route.request(),path=new URL(req.url()).pathname;
   if(req.method()==="POST"){
    const token=req.headers()["x-starlight-control"];
    assert.ok(tokens.has(token),"Mutation must use a token obtained from permissions");
    assert.ok(!used.has(token),"Every explicit write must fetch a fresh token in this fixture");
    used.add(token);
    const body=req.postDataJSON();posts.push({path,body});
    if(path==="/loop/providers/config"){
     if(failSave)return route.fulfill({status:400,json:{ok:false,error:"Rejected "+(body.api_key || "requested settings")}});
     const item=saved.providers[body.provider];
     item.base_url=body.base_url;item.model=body.model;item.last_test=null;
     if(body.api_key)item.key_configured=true;
     if(body.clear_key)item.key_configured=false;
     saved.mode=body.mode;
     saved.config[body.provider==="cloud"?"router_url":"local_url"]=body.base_url;
     saved.config[body.provider+"_model"]=body.model;
     const active=saved.mode==="local"?"local":"cloud";
     saved.active={provider:active,model:saved.providers[active].model,state:"configured"};
     return route.fulfill({json:{ok:true,changed:["mode","model"],settings:saved}});
    }
    if(path==="/loop/providers/test"){
     const test={ok:false,reachable:true,native_tools:false,error:"HTTP 401",checked_at:1700000000,elapsed_ms:3};
     saved.providers[body.provider].last_test=test;
     return route.fulfill({json:{ok:false,test,settings:saved}});
    }
    if(path==="/loop/config"){
     if(failToggle)return route.fulfill({json:{ok:false,error:"Voice change rejected",changed:{}}});
     const changed={};
     for(const [key,value] of Object.entries(body)){
      voice[key]=value;
      if(value && typeof value==="object")for(const [sub,item] of Object.entries(value))changed[key+"."+sub]=item;
      else changed[key]=value;
     }
     return route.fulfill({json:{ok:true,status:"ok",persisted:true,changed}});
    }
    unexpected.push(path);return route.fulfill({status:400,json:{error:"Unexpected fixture mutation"}});
   }
   if(path==="/loop/providers")return route.fulfill({json:saved});
   if(path==="/loop/config")return route.fulfill({json:voice});
   if(path==="/loop/permissions"){const token="fixture-control-"+(++count);tokens.add(token);return route.fulfill({json:{mode:"ask",label:"Ask every time",control_token:token}});}
   if(path==="/loop/activity")return route.fulfill({json:{active:[],recent:[],counts:{},provider:{provider:"local",model:"previous-runtime-model"},assistant:{},pending_approvals:[]}});
   if(path==="/loop/stats")return route.fulfill({json:{mic_muted:false,persona:"moonlight"}});
   if(path==="/loop/events")return route.fulfill({json:{events:[]}});
   unexpected.push(path);return route.fulfill({status:404,json:{error:"Unexpected fixture read"}});
  });
  await page.route("**/tts/voices",route=>route.fulfill({json:{voices:[]}}));
  await page.goto(url,{waitUntil:"domcontentloaded"});
  const panel=page.getByRole("region",{name:"Model and provider settings"});
  await panel.getByText("Loaded saved settings.",{exact:true}).waitFor();
  assert.equal(posts.length,0,"Opening model settings must not save or call a model");
  assert.match(await panel.locator("dl").innerText(),/Not tested/);
  assert.ok(!(await page.locator("body").innerText()).includes("unexpected-secret-field"));
  await page.getByRole("heading",{name:"Configured model · next turn",exact:true}).waitFor();
  await panel.locator("summary").click();
  await panel.getByLabel("Requested mode",{exact:true}).selectOption("omni");
  await panel.getByLabel("Model ID",{exact:true}).fill("cloud-next/exact-id");
  const key=panel.getByLabel("Replace API key",{exact:true});
  assert.equal(await key.getAttribute("type"),"password");
  await key.fill("fixture-ui-secret");
  assert.ok(!(await page.locator("body").innerText()).includes("fixture-ui-secret"));
  assert.equal(await panel.getByRole("button",{name:"Test saved settings",exact:true}).isDisabled(),true);
  await panel.getByRole("button",{name:"Save provider settings",exact:true}).click();
  await panel.getByText(/Saved\. Connection status/).waitFor();
  assert.deepEqual(posts.at(-1).body,{provider:"cloud",mode:"omni",base_url:"https://gateway.example/v1",model:"cloud-next/exact-id",api_key:"fixture-ui-secret"});
  assert.equal(await key.inputValue(),"");
  assert.match(await panel.locator("dl").innerText(),/cloud-next\/exact-id/);
  assert.match(await panel.locator("dl").innerText(),/Not tested/);
  await panel.getByRole("button",{name:"Test saved settings",exact:true}).click();
  await panel.getByText("Connection test failed: HTTP 401",{exact:true}).waitFor();
  assert.match(await panel.locator("dl").innerText(),/Test failed/);
  assert.deepEqual(posts.at(-1).body,{provider:"cloud"});
  await panel.getByLabel("Model ID",{exact:true}).fill("cloud-next-two");
  await panel.getByRole("button",{name:"Save provider settings",exact:true}).click();
  await panel.getByText(/Saved\. Connection status/).waitFor();
  assert.ok(!Object.hasOwn(posts.at(-1).body,"api_key"),"Blank keeps a saved key");
  await panel.getByLabel("Remove the saved key for this provider").check();
  await panel.getByRole("button",{name:"Save provider settings",exact:true}).click();
  await panel.getByText(/Saved\. Connection status/).waitFor();
  assert.equal(posts.at(-1).body.clear_key,true);
  failSave=true;
  await panel.getByLabel("Requested mode",{exact:true}).selectOption("both");
  await key.fill("secret-on-error");
  await panel.getByRole("button",{name:"Save provider settings",exact:true}).click();
  await panel.getByRole("alert").getByText("Rejected [redacted]",{exact:true}).waitFor();
  assert.equal(saved.mode,"omni");
  assert.ok(!(await panel.locator("dl").innerText()).includes("Cloud → local fallback"));
  assert.ok(!(await page.locator("body").innerText()).includes("secret-on-error"));
  const afterFailure=posts.length;await sleep(250);
  assert.equal(posts.length,afterFailure,"Do not replay rejected save requests");
  await panel.getByRole("button",{name:"Refresh",exact:true}).click();
  await panel.getByText("Loaded saved settings.",{exact:true}).waitFor();
  assert.equal(await panel.getByLabel("Requested mode",{exact:true}).inputValue(),"omni");
  const pipeline=page.getByRole("region",{name:"Voice settings",exact:true});
  await pipeline.locator("summary").click();
  await pipeline.getByLabel("Voice assistant",{exact:true}).click();
  await pipeline.getByText("Saved and confirmed.",{exact:true}).waitFor();
  assert.equal(await pipeline.getByLabel("Voice assistant",{exact:true}).isChecked(),false);
  failToggle=true;
  await pipeline.getByLabel("Voice assistant",{exact:true}).click();
  await pipeline.getByRole("alert").getByText("Voice change rejected",{exact:true}).waitFor();
  assert.equal(await pipeline.getByLabel("Voice assistant",{exact:true}).isChecked(),false,"Failed toggle must not optimistically change the saved value");
  assert.equal(posts.length,afterFailure+2);
  await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false,"Provider forms must fit a phone width");
  assert.deepEqual(unexpected,[]);assert.deepEqual(errors,[]);
  console.log("PROVIDER UI PASS · current HUD saved mode/model, exact nonce writes, masked key replacement/keep/removal, test failure, no replay, voice readback, mobile width");
 }finally{
  if(browser)await browser.close();
  if(child.exitCode===null)child.kill();
  rmSync(preview,{recursive:true,force:true});
 }
})().catch(error=>{console.error(error);process.exitCode=1;});
