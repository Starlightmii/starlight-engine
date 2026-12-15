/* Actual Scene component, isolated browser/profile, no engine endpoints. */
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const http=require("node:http");
const crypto=require("node:crypto");
const {once}=require("node:events");
const {build}=require("esbuild");
const {chromium}=require("playwright");
const sleep=ms=>new Promise(done=>setTimeout(done,ms));

(async()=>{
 const out=process.env.STARLIGHT_FIXTURE_DIR;
 if(!out)throw new Error("STARLIGHT_FIXTURE_DIR is required");
 const dir=path.resolve(out);fs.mkdirSync(dir,{recursive:true});
 const source=path.join(__dirname,"src/three/Scene.tsx");
 const harness=[
  'import React from "react";',
  'import {createRoot} from "react-dom/client";',
  'import Scene from "./src/three/Scene";',
  'import {useHolo} from "./src/store/holo";',
  'useHolo.setState({uiMode:"holo",quality:"low",qualityTier:"low",calmMode:true,booted:true});',
  'const root=createRoot(document.getElementById("root"));',
  'window.__unmount=()=>root.unmount();',
  'root.render(React.createElement(Scene));',
  'window.__fixtureReady=true;',
 ].join("\n");
 await build({stdin:{contents:harness,resolveDir:__dirname,sourcefile:"visibility-fixture.tsx",loader:"tsx"},
  outfile:path.join(dir,"fixture.js"),bundle:true,format:"iife",platform:"browser",
  define:{"process.env.NODE_ENV":'"production"'},logLevel:"silent"});
 const html='<!doctype html><style>html,body,#root{margin:0;width:100%;height:100%;--input-band-h:0px}</style><div id="root"></div><script src="/fixture.js"></script>';
 const server=http.createServer((req,res)=>{
  if(req.url==="/"){res.setHeader("content-type","text/html");res.end(html);}
  else if(req.url==="/fixture.js"){res.setHeader("content-type","text/javascript");fs.createReadStream(path.join(dir,"fixture.js")).pipe(res);}
  else res.writeHead(404).end();
 }).listen(0,"127.0.0.1");
 await once(server,"listening");
 const origin="http://127.0.0.1:"+server.address().port;
 let browser;
 try{
  browser=await chromium.launch({headless:true,chromiumSandbox:true,args:["--enable-automation"],
   executablePath:process.env.CHROMIUM_PATH});
  const cdp=await browser.newBrowserCDPSession(),command=await cdp.send("Browser.getBrowserCommandLine");
  assert.ok(!command.arguments.some(arg=>["--no-sandbox","--disable-setuid-sandbox"].includes(arg)));
  const page=await browser.newPage({viewport:{width:900,height:700},reducedMotion:"reduce"});
  const errors=[],unexpected=[];
  page.on("pageerror",error=>errors.push(error.message));
  await page.route("**/*",route=>{
   if(route.request().url().startsWith(origin+"/")&&route.request().method()==="GET")return route.continue();
   unexpected.push({url:route.request().url(),method:route.request().method()});return route.abort();
  });
  await page.addInitScript(()=>{
   let hidden=true;
   Object.defineProperty(document,"hidden",{configurable:true,get:()=>hidden});
   window.__setHidden=value=>{hidden=value;document.dispatchEvent(new Event("visibilitychange"));};
   const listeners=new Set(),add=document.addEventListener.bind(document),remove=document.removeEventListener.bind(document);
   document.addEventListener=(name,fn,...args)=>{if(name==="visibilitychange")listeners.add(fn);return add(name,fn,...args);};
   document.removeEventListener=(name,fn,...args)=>{if(name==="visibilitychange")listeners.delete(fn);return remove(name,fn,...args);};
   window.__visibilityListeners=()=>listeners.size;
   const getContext=HTMLCanvasElement.prototype.getContext,wrapped=new WeakSet();
   HTMLCanvasElement.prototype.getContext=function(...args){
    const context=getContext.apply(this,args);
    if(context&&String(args[0]).startsWith("webgl")&&!wrapped.has(context)){
     wrapped.add(context);
     for(const name of ["drawArrays","drawElements"]){
      const draw=context[name].bind(context),canvas=this;
      context[name]=(...values)=>{canvas.__fixtureDraws=(canvas.__fixtureDraws||0)+1;return draw(...values);};
     }
    }
    return context;
   };
  });
  await page.goto(origin+"/",{waitUntil:"load"});
  await page.waitForFunction(()=>window.__fixtureReady&&document.querySelector("[data-holo-scene] canvas"));
  await page.waitForFunction(()=>document.querySelector("[data-holo-scene] canvas").__fixtureDraws>0,undefined,{timeout:15000});
  const draws=()=>page.locator("[data-holo-scene] canvas").evaluate(canvas=>canvas.__fixtureDraws||0);
  await sleep(350);
  const initial=await draws();
  await page.evaluate(()=>window.__setHidden(false));
  await sleep(800);
  const firstResume=await draws();
  await page.evaluate(()=>window.__setHidden(true));
  await sleep(350);
  const paused=await draws();await sleep(350);const stillPaused=await draws();
  await page.evaluate(()=>window.__setHidden(false));
  await sleep(600);
  const secondResume=await draws();
  const mountedListeners=await page.evaluate(()=>window.__visibilityListeners());
  await page.evaluate(()=>window.__unmount());await sleep(100);
  const remainingListeners=await page.evaluate(()=>window.__visibilityListeners());
  const cases=[
   {case:"hidden_mount_resumes_on_visibility",ok:firstResume>initial+10},
   {case:"hidden_scene_stops_continuous_draws",ok:stillPaused===paused},
   {case:"second_visibility_cycle_resumes",ok:secondResume>stillPaused+10},
   {case:"visibility_listener_removed_on_unmount",ok:mountedListeners>0&&remainingListeners===0},
  ];
  const receipt={ok:cases.every(row=>row.ok)&&!errors.length&&!unexpected.length,normal_sandbox:true,
   production_requests:0,source_sha256:crypto.createHash("sha256").update(fs.readFileSync(source)).digest("hex"),
   draws:{initial,firstResume,paused,stillPaused,secondResume},cases,errors,unexpected_requests:unexpected};
  if(process.env.STARLIGHT_RECEIPT)fs.writeFileSync(process.env.STARLIGHT_RECEIPT,JSON.stringify(receipt,null,2)+"\n");
  console.log(JSON.stringify(receipt,null,2));if(!receipt.ok)process.exitCode=1;
 }finally{
  if(browser)await browser.close();
  await new Promise(done=>server.close(done));
 }
})().catch(error=>{console.error(error);process.exitCode=1;});
