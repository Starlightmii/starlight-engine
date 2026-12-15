/* Read-only production UI verification; never save or test a provider. */
const assert=require("node:assert/strict");
const {writeFileSync}=require("node:fs");
const {join}=require("node:path");
const {chromium}=require("playwright");
(async()=>{
 let browser;
 const evidence={read_only:true,production_mutations:0};
 try{
  const executablePath="/home/starlight/.local/opt/google-chrome/current/google-chrome";
  browser=await chromium.launch({headless:true,chromiumSandbox:true,executablePath,args:["--enable-automation"]});
  const page=await browser.newPage({viewport:{width:1180,height:1000},reducedMotion:"reduce"});
  const errors=[],mutations=[];
  page.on("pageerror",e=>errors.push(e.message));
  await page.route("**/*",async route=>{
   const request=route.request();
   if(!["GET","HEAD"].includes(request.method())){
    mutations.push({method:request.method(),path:new URL(request.url()).pathname});
    return route.abort("blockedbyclient");
   }
   return route.continue();
  });
  const response=await page.goto("http://127.0.0.1:5174/",{waitUntil:"domcontentloaded",timeout:30000});
  assert.equal(response.status(),200);
  const panel=page.getByRole("region",{name:"Model and provider settings"});
  await panel.getByText("Loaded saved settings.",{exact:true}).waitFor({timeout:30000});
  const api=await page.request.get("http://127.0.0.1:5174/loop/providers");
  assert.equal(api.status(),200);
  const saved=await api.json();
  if(process.env.EXPECTED_MODE)assert.equal(saved.mode,process.env.EXPECTED_MODE);
  if(process.env.EXPECTED_MODEL)assert.equal(saved.config.cloud_model,process.env.EXPECTED_MODEL);
  const configured=page.getByTestId("configured-model-card");
  await configured.getByRole("heading",{name:"Configured model · next turn",exact:true}).waitFor({timeout:10000});
  assert.ok((await configured.innerText()).includes(saved.config.cloud_model));
  const last=saved.last_request || {};
  if(typeof last.model==="string")await configured.getByText("Last model request: "+last.model,{exact:true}).waitFor({timeout:10000});
  if(typeof last.reported_model==="string" && last.reported_model!==(last.requested_model || last.model))
    await configured.getByText("Reported model: "+last.reported_model,{exact:true}).waitFor({timeout:10000});
  const lastCheck=saved.providers?.cloud?.last_test;
  if(typeof lastCheck?.ok==="boolean")assert.match(await panel.locator("dl").innerText(),lastCheck.ok?/Test passed/:/Test failed/);
  const running=page.getByTestId("running-model-card");
  evidence.running_card=await running.count()?await running.innerText():null;
  evidence.last_request={provider:last.provider,requested_model:last.requested_model || last.model,
    reported_model:last.reported_model,ok:last.ok,checked_at:last.checked_at};
  evidence.separate_model_labels_verified=true;
  if(process.env.EXPECTED_TEST_FAILED==="1"){
    assert.equal(saved.providers?.cloud?.last_test?.ok,false);
    assert.match(await panel.locator("dl").innerText(),/Test failed/);
  }
  await panel.locator("summary").click();
  assert.equal(await panel.getByLabel("Model ID",{exact:true}).inputValue(),saved.config.cloud_model);
  assert.equal(await panel.getByLabel("API base URL",{exact:true}).inputValue(),saved.config.router_url);
  const key=panel.getByLabel("Replace API key",{exact:true});
  assert.equal(await key.inputValue(),"");
  assert.equal(await key.getAttribute("type"),"password");
  assert.equal(mutations.length,0);
  assert.deepEqual(errors,[]);
  const session=await browser.newBrowserCDPSession();
  const cmd=await session.send("Browser.getBrowserCommandLine");
  assert.ok(!cmd.arguments.includes("--no-sandbox"));
  assert.ok(!cmd.arguments.includes("--disable-setuid-sandbox"));
  const report=process.env.UI_REPORT_DIR;
  await panel.screenshot({path:join(report,"production-provider-settings.png")});
  evidence.observed_at=new Date().toISOString();
  evidence.telemetry=saved.telemetry;
  evidence.configured_card=await configured.innerText();
  evidence.mode=saved.mode;
  evidence.active={provider:(saved.configured||saved.active)?.provider,model:(saved.configured||saved.active)?.display_model || (saved.configured||saved.active)?.model,state:(saved.configured||saved.active)?.state};
  evidence.cloud={model:saved.config.cloud_model,key_configured:saved.providers?.cloud?.key_configured,state:saved.providers?.cloud?.state,last_test_ok:saved.providers?.cloud?.last_test?.ok,checked_at:saved.providers?.cloud?.last_test?.checked_at};
  evidence.panel_text=await panel.locator("dl").innerText();
  evidence.browser={version:browser.version(),executable:executablePath,normal_sandbox:true};
  evidence.errors=errors;evidence.blocked_mutations=mutations;evidence.status="passed";
 }catch(error){evidence.status="failed";evidence.error=String(error.message || error);throw error;}
 finally{
  if(browser)await browser.close();
  if(process.env.UI_REPORT_DIR)writeFileSync(join(process.env.UI_REPORT_DIR,"production-provider-ui.json"),JSON.stringify(evidence,null,2)+"\n");
 }
})().catch(error=>{console.error(error.message);process.exitCode=1;});
