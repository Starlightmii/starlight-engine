/* Persona settings use synthetic API fixtures; Chrome retains its normal sandbox. */
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const http=require("node:http");
const {once}=require("node:events");
const {chromium}=require("playwright");
const sleep=ms=>new Promise(done=>setTimeout(done,ms));
async function eventually(check,message,timeout=6000){
 const end=Date.now()+timeout;
 while(Date.now()<end){if(await check())return;await sleep(30);}
 throw new Error(message);
}
(async()=>{
 const dist=path.resolve(process.env.STARLIGHT_HUD_DIST || path.join(__dirname,"dist"));
 const server=http.createServer((req,res)=>{
  const clean=new URL(req.url,"http://fixture").pathname;
  const file=path.resolve(dist,"."+(clean==="/" ? "/index.html" : clean));
  if(!file.startsWith(dist+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile()){res.writeHead(404).end();return;}
  const mime={".html":"text/html",".js":"text/javascript",".css":"text/css",".json":"application/json",".svg":"image/svg+xml"};
  res.setHeader("content-type",mime[path.extname(file)]||"application/octet-stream");
  fs.createReadStream(file).pipe(res);
 }).listen(0,"127.0.0.1");
 await once(server,"listening");
 let browser;
 const results=[];
 try{
  browser=await chromium.launch({headless:true,chromiumSandbox:true,args:["--enable-automation"],executablePath:process.env.CHROMIUM_PATH});
  const cdp=await browser.newBrowserCDPSession(),cmd=await cdp.send("Browser.getBrowserCommandLine");
  assert.ok(!cmd.arguments.some(arg=>["--no-sandbox","--disable-setuid-sandbox"].includes(arg)));
  const cases=(process.env.STARLIGHT_CASES || "http_without_websocket,pending_success,partial_ack,wrong_ack,unconfirmed_ack,readback_mismatch,failed_after_close,external,shared_voice_completion,palette_pending,palette_failure").split(",");
  for(const name of cases){
   const page=await browser.newPage({viewport:{width:1280,height:1000},reducedMotion:"reduce"});
   page.setDefaultTimeout(7000);
   await page.addInitScript(offline=>{
    window.__persona_messages=[];
    class FixtureSocket{
     static OPEN=1;static CLOSED=3;
     constructor(){this.readyState=offline?3:0;if(!offline)setTimeout(()=>{this.readyState=1;this.onopen?.(new Event("open"));},0);}
     send(data){window.__persona_messages.push(JSON.parse(data));}
     close(){this.readyState=3;}
    }
    window.WebSocket=FixtureSocket;
   },name==="http_without_websocket");
   let selected="moonlight",voiceLoop=true,unavailable=false,sequence=0,nonce=0,held=null,heldSeen=false;
   const tokens=new Set(),used=new Set(),posts=[],errors=[];
   const phrases={moonlight:["luna from voice engine"],zero_two:["zero from voice engine"]};
   const meta=()=>({instance_id:"persona-fixture",sequence:++sequence,generated_at:new Date().toISOString()});
   page.on("pageerror",error=>errors.push(error.message));
   await page.route("**/*",async route=>{
    const req=route.request(),p=new URL(req.url()).pathname;
    if(req.method()!=="GET"&&req.method()!=="HEAD"){
     assert.equal(p,"/loop/config");
     const token=req.headers()["x-starlight-control"];assert.ok(tokens.has(token));assert.ok(!used.has(token));used.add(token);
     const body=req.postDataJSON();posts.push({path:p,body});
     if(name==="shared_voice_completion"){
      assert.deepEqual(body,{voice_loop:false});heldSeen=true;
      await new Promise(done=>{held=done;});held=null;voiceLoop=false;
      return route.fulfill({json:{ok:true,status:"ok",persisted:true,changed:{voice_loop:false}}});
     }
     assert.deepEqual(Object.keys(body),["persona"]);
     if(["pending_success","failed_after_close","palette_pending","palette_failure"].includes(name)){heldSeen=true;await new Promise(done=>{held=done;});held=null;}
     if(name==="failed_after_close"||name==="palette_failure")return route.fulfill({status:503,json:{error:"Synthetic persona request failed"}});
     if(name==="partial_ack")return route.fulfill({json:{ok:true,status:"partial",persisted:false,changed:{persona:body.persona},errors:{persistence_error:"Synthetic durability failure"}}});
     if(name==="unconfirmed_ack")return route.fulfill({json:{ok:true,status:"ok",changed:{persona:body.persona}}});
     if(name==="wrong_ack")return route.fulfill({json:{ok:true,status:"ok",persisted:true,changed:{persona:"moonlight"}}});
     if(name!=="readback_mismatch")selected=body.persona;
     return route.fulfill({json:{ok:true,status:"ok",persisted:true,changed:{persona:body.persona}}});
    }
    if(p==="/loop/permissions"){const token="persona-fixture-control-"+(++nonce);tokens.add(token);return route.fulfill({json:{control_token:token,mode:"ask",label:"Ask"}});}
    if(p==="/loop/config")return route.fulfill(unavailable?{status:503,json:{error:"Fixture disconnected"}}:{json:{persona:selected,voice_loop:voiceLoop,telemetry:meta()}});
    if(p==="/loop/stats")return route.fulfill({json:{persona:selected,wake_words:phrases,wake:{last_scores:{},threshold:{}},capture:{rms:0},telemetry:meta()}});
    if(p==="/engine/capabilities")return route.fulfill({json:{personas:{
     moonlight:{name:"Moonlight",wake_phrase:"stale legacy moon",color:"#66eaff",voice_id:"legacy-qiqi"},
     zero_two:{name:"Zero Two",wake_phrase:"stale legacy zero",color:"#ff6699",voice_id:"legacy-zero"}
    }}});
    if(p==="/engine/events")return route.fulfill({contentType:"text/event-stream",body:": fixture keepalive\n\n"});
    if(p==="/engine/timeline")return route.fulfill({json:{timeline:[]}});
    if(p==="/engine/health")return route.fulfill({json:{ok:true,uptime_s:100}});
    if(["/engine/","/loop/","/tts/","/asr/","/fast/","/router/","/bridge/"].some(prefix=>p.startsWith(prefix)))return route.fulfill({json:{}});
    return route.continue();
   });
   const open=async()=>{
    await page.getByRole("button",{name:"persona drawer",exact:true}).click();
    const dialog=page.getByRole("dialog",{name:"PERSONA",exact:true});await dialog.waitFor();
    await dialog.getByRole("button").filter({hasText:"ZERO TWO"}).waitFor();
    return dialog;
   };
   try{
    await page.goto("http://127.0.0.1:"+server.address().port+"/?view=holo",{waitUntil:"domcontentloaded"});
    if(name==="shared_voice_completion"){
     await page.getByRole("button",{name:"settings drawer",exact:true}).click();
     const settings=page.getByRole("dialog",{name:"SETTINGS",exact:true});
     await settings.getByText("Configure voice pipeline",{exact:true}).click();
     const toggle=settings.getByRole("checkbox",{name:"Voice assistant",exact:true});
     await eventually(async()=>!(await toggle.isDisabled()),"Voice setting did not become available");
     await toggle.uncheck();
     await eventually(async()=>heldSeen,"Shared voice request was not held");
     await settings.getByRole("button",{name:"close drawer",exact:true}).click();
     const dialog=await open(),zero=dialog.getByRole("button").filter({hasText:"ZERO TWO"});
     await dialog.getByText("Another voice settings request is in progress…",{exact:true}).waitFor();
     assert.equal(await zero.isDisabled(),true);
     held();held=null;
     await eventually(async()=>!(await zero.isDisabled()),"Persona remained blocked after the shared voice request completed");
     assert.ok(!(await dialog.innerText()).includes("Another voice settings request"));
     assert.ok(!(await dialog.innerText()).includes("persona saved"));
     assert.equal(posts.length,1);assert.deepEqual(posts[0].body,{voice_loop:false});
     assert.deepEqual(await page.evaluate(()=>window.__persona_messages.filter(x=>x.type==="force_persona")),[]);
     assert.deepEqual(errors,[]);
     results.push({case:name,ok:true,synthetic_mutations:posts.length});continue;
    }
    if(name.startsWith("palette_")){
     await page.keyboard.press("Control+k");
     const palette=page.getByRole("dialog",{name:"command palette",exact:true});
     await palette.getByText("Switch persona → ZERO TWO",{exact:true}).click();
     await eventually(async()=>heldSeen&&posts.length===1,"Palette did not use the acknowledged persona action");
     const dialog=await open(),zero=dialog.getByRole("button").filter({hasText:"ZERO TWO"});
     assert.equal(await zero.isDisabled(),true);
     assert.ok(!(await page.locator("body").innerText()).includes("persona saved"));
     await page.keyboard.press("Control+k");
     await page.getByRole("dialog",{name:"command palette",exact:true}).getByText("Switch persona → MOONLIGHT",{exact:true}).click();
     assert.equal(posts.length,1,"A second entry point duplicated the pending mutation");
     held();held=null;
     if(name==="palette_failure"){
      await dialog.getByRole("alert").waitFor();
      assert.match(await dialog.getByRole("alert").innerText(),/Synthetic persona request failed/);
      assert.ok(!(await page.locator("body").innerText()).includes("persona saved"));
      assert.equal(await zero.getAttribute("aria-pressed"),"false");
     }else{
      await dialog.getByText("Zero Two persona saved and confirmed.",{exact:true}).waitFor();
      assert.equal(await zero.getAttribute("aria-pressed"),"true");
     }
     assert.equal(posts.length,1);
     assert.deepEqual(await page.evaluate(()=>window.__persona_messages.filter(x=>x.type==="force_persona")),[]);
     assert.deepEqual(errors,[]);
     results.push({case:name,ok:true,synthetic_mutations:posts.length});continue;
    }
    let dialog=await open();
    let zero=dialog.getByRole("button").filter({hasText:"ZERO TWO"});
    if(name==="external"){
     await dialog.getByText("Current persona: Moonlight",{exact:true}).waitFor();
     assert.match(await dialog.innerText(),/luna from voice engine/);
     assert.ok(!(await dialog.innerText()).includes("stale legacy"));
     selected="zero_two";phrases.zero_two=["external voice phrase"];
     await dialog.getByText("Current persona: Zero Two",{exact:true}).waitFor();
     await eventually(async()=>(await zero.innerText()).includes("external voice phrase"),"External wake phrase did not update");
     assert.equal(await zero.getAttribute("aria-pressed"),"true");
     unavailable=true;
     await eventually(async()=>(await dialog.innerText()).includes("Disconnected"),"Persona did not become disconnected");
     assert.equal(await zero.isDisabled(),true);
     assert.equal(await dialog.getByRole("button").filter({hasText:"MOONLIGHT"}).isDisabled(),true);
     unavailable=false;selected=null;
     await dialog.getByText("Current persona: Not reported",{exact:true}).waitFor();
     assert.equal(await zero.getAttribute("aria-pressed"),"false");
     const moon=dialog.getByRole("button").filter({hasText:"MOONLIGHT"});
     await eventually(async()=>!(await moon.isDisabled()),"Unknown initial persona should remain selectable");
     await moon.click();
     await dialog.getByText("Moonlight persona saved and confirmed.",{exact:true}).waitFor();
    }else{
     await eventually(async()=>!(await zero.isDisabled()),"Persona control did not become available");
     await zero.click();
     await eventually(async()=>posts.length===1,"Persona click did not use the authoritative config endpoint",1500);
     if(name==="pending_success"||name==="failed_after_close"){
      assert.ok(heldSeen);
      assert.equal(await zero.isDisabled(),true);
      assert.ok(!(await page.locator("body").innerText()).includes("persona saved"));
      await dialog.getByRole("button",{name:"close drawer",exact:true}).click();
      dialog=await open();zero=dialog.getByRole("button").filter({hasText:"ZERO TWO"});
      assert.equal(await zero.isDisabled(),true,"Reopening must not duplicate a pending persona request");
      held();held=null;
     }
     if(["partial_ack","wrong_ack","unconfirmed_ack","readback_mismatch","failed_after_close"].includes(name)){
      await dialog.getByRole("alert").waitFor();
      assert.ok(!(await page.locator("body").innerText()).includes("persona saved"));
      assert.equal(await zero.getAttribute("aria-pressed"),"false");
      if(name==="failed_after_close")assert.match(await dialog.getByRole("alert").innerText(),/Synthetic persona request failed/);
     }else{
      await dialog.getByText("Zero Two persona saved and confirmed.",{exact:true}).waitFor();
      assert.equal(await zero.getAttribute("aria-pressed"),"true");
     }
    }
    assert.equal(posts.length,1,"No automatic mutation replay");
    assert.deepEqual(await page.evaluate(()=>window.__persona_messages.filter(x=>x.type==="force_persona")),[],"Persona must not use legacy WS fallback");
    assert.deepEqual(errors,[]);
    results.push({case:name,ok:true,synthetic_mutations:posts.length});
   }catch(error){results.push({case:name,ok:false,error:error.message,synthetic_mutations:posts.length});}
   finally{if(held){held();held=null;await sleep(100);}await page.close();}
  }
  const receipt={ok:results.every(x=>x.ok),normal_sandbox:true,production_mutations:0,cases:results};
  if(process.env.STARLIGHT_RECEIPT)fs.writeFileSync(process.env.STARLIGHT_RECEIPT,JSON.stringify(receipt,null,2)+"\n");
  console.log(JSON.stringify(receipt,null,2));
  if(!receipt.ok)process.exitCode=1;
 }finally{
  if(browser)await browser.close();
  await new Promise(done=>server.close(done));
 }
})().catch(error=>{console.error(error);process.exitCode=1;});
