/* Isolated static HUD + fixture APIs, real Chrome with its normal sandbox. */
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const http=require("node:http");
const {once}=require("node:events");
const {chromium}=require("playwright");
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
(async()=>{
 const dist=path.resolve(process.env.STARLIGHT_HUD_DIST || path.join(__dirname,"dist"));
 const server=http.createServer((req,res)=>{
  const clean=new URL(req.url,"http://fixture").pathname;
  const file=path.resolve(dist,"."+ (clean==="/" ? "/index.html" : clean));
  if(!file.startsWith(dist+path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()){res.writeHead(404).end();return;}
  const mime={".html":"text/html",".js":"text/javascript",".css":"text/css",".json":"application/json",".svg":"image/svg+xml"};
  res.setHeader("content-type",mime[path.extname(file)]||"application/octet-stream");
  fs.createReadStream(file).pipe(res);
 }).listen(0,"127.0.0.1");
 await once(server,"listening");
 let browser;
 try {
  browser=await chromium.launch({headless:true,chromiumSandbox:true,executablePath:process.env.CHROMIUM_PATH});
  const page=await browser.newPage({viewport:{width:1440,height:1000},reducedMotion:"reduce"});
  const errors=[],mutations=[];
  page.on("pageerror",error=>errors.push(error.message));
  let unavailable=false,delay=0,inflight=0,maxInflight=0;
  let gpu={util:null,temp:null,vram_used_mb:null,vram_total_mb:null,vram_budget_mb:null};
  await page.route("**/*",async route=>{
   const req=route.request(),url=new URL(req.url());
   if(req.method()!=="GET" && req.method()!=="HEAD"){mutations.push(url.pathname);return route.fulfill({status:400,json:{error:"No writes in this fixture"}});}
   const p=url.pathname;
   if(p==="/engine/resources"){
    inflight++;maxInflight=Math.max(maxInflight,inflight);
    try{if(delay)await pause(delay);await route.fulfill(unavailable?{status:503,json:{error:"fixture unavailable"}}:{json:{gpu,engines:{},ts:Date.now()/1000}});}
    catch{}finally{inflight--;}
    return;
   }
   if(p==="/engine/events")return route.fulfill({status:200,contentType:"text/event-stream",body:": fixture keepalive\n\n"});
   if(p==="/engine/timeline")return route.fulfill({json:{timeline:[]}});
   if(p==="/engine/capabilities")return route.fulfill({json:{personas:{}}});
   if(p==="/engine/health")return route.fulfill({json:{ok:true,uptime_s:15}});
   if(p==="/loop/providers")return route.fulfill({json:{mode:"local",config:{},active:{provider:"local",model:"fixture"},providers:{local:{base_url:"http://fixture",model:"fixture"},cloud:{base_url:"http://fixture",model:"cloud"}}}});
   if(p==="/loop/config")return route.fulfill({json:{voice_loop:true}});
   if(p==="/loop/debug/wake" || p==="/engine/debug/wake")return route.fulfill({json:{wake:{},capture:{rms:0}}});
   if(p.startsWith("/engine/") || p.startsWith("/loop/") || p.startsWith("/tts/") || p.startsWith("/asr/") || p.startsWith("/fast/") || p.startsWith("/router/") || p.startsWith("/bridge/"))
    return route.fulfill({json:{}});
   return route.continue();
  });
  await page.goto("http://127.0.0.1:"+server.address().port+"/?view=holo",{waitUntil:"domcontentloaded"});
  const card=page.getByTestId("local-resource-card");
  await card.waitFor({timeout:20000}).catch(async error=>{console.error(JSON.stringify({pageErrors:errors,body:(await page.locator("body").innerText()).slice(0,1500)}));throw error;});
  await page.waitForFunction(()=>document.querySelector('[data-testid="resource-feed-status"]')?.textContent==="LIVE");
  assert.match(await card.innerText(),/Unknown \/ Unknown MiB/);
  assert.ok(!(await card.innerText()).includes("6144"));
  assert.ok(!(await card.innerText()).includes("5500"));
  gpu={util:12,temp:51,vram_used_mb:2048,vram_total_mb:8192,vram_budget_mb:7000};
  await page.waitForFunction(()=>document.querySelector('[data-testid="local-resource-card"]')?.textContent.includes("2048 / 8192 MiB"));
  assert.match(await card.innerText(),/LOCAL GPU/);
  delay=2500;maxInflight=0;
  await pause(4300);
  assert.equal(maxInflight,1,"Resource polls must not overlap while an earlier GET is pending.");
  delay=0;unavailable=true;
  await page.waitForFunction(()=>document.querySelector('[data-testid="resource-feed-status"]')?.textContent==="STALE",undefined,{timeout:10000});
  assert.match(await card.innerText(),/Last confirmed resource reading/i);
  unavailable=false;
  await page.waitForFunction(()=>document.querySelector('[data-testid="resource-feed-status"]')?.textContent==="LIVE",undefined,{timeout:10000});
  assert.deepEqual(mutations,[]);
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({ok:true,checks:["unknown capacity and budget","local resource attribution","nonoverlapping GETs","independent stale state","recovery"],mutations:0}));
 }finally{
  if(browser)await browser.close();
  await new Promise(resolve=>server.close(resolve));
 }
})().catch(error=>{console.error(error);process.exitCode=1;});
