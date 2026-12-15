/* Real HUD transport modules against synthetic SSE/WS and read-only fixtures. */
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const http=require("node:http");
const crypto=require("node:crypto");
const {once}=require("node:events");
const {build}=require("esbuild");
const {chromium}=require("playwright");

(async()=>{
 const out=process.env.STARLIGHT_FIXTURE_DIR;
 if(!out)throw new Error("STARLIGHT_FIXTURE_DIR is required");
 const dir=path.resolve(out);fs.mkdirSync(dir,{recursive:true});
 const harness=[
  'import {startConnections} from "./src/net/connections";',
  'import {startWs,sendWs} from "./src/net/ws";',
  'import {useHolo} from "./src/store/holo";',
  'window.__snapshot=()=>{const s=useHolo.getState();return {tokens:s.llmTokens,turns:s.turns.length,persona:s.persona,phase:s.phase,online:s.online,wsConnected:s.wsConnected};};',
  'window.__sendControl=()=>sendWs({type:"stop_tts"});',
  'startConnections();startWs();window.__fixtureReady=true;',
 ].join("\n");
 await build({stdin:{contents:harness,resolveDir:__dirname,sourcefile:"transport-fixture.ts",loader:"ts"},
  outfile:path.join(dir,"fixture.js"),bundle:true,format:"iife",platform:"browser",
  define:{"process.env.NODE_ENV":'"production"'},logLevel:"silent"});
 const server=http.createServer((req,res)=>{
  if(req.url==="/"){res.setHeader("content-type","text/html");res.end('<!doctype html><script src="/fixture.js"></script>');}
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
  const page=await browser.newPage(),errors=[],unexpected=[];
  page.on("pageerror",error=>errors.push(error.message));
  await page.route("**/*",route=>{
   if(route.request().url().startsWith(origin+"/")&&route.request().method()==="GET")return route.continue();
   unexpected.push({url:route.request().url(),method:route.request().method()});return route.abort();
  });
  await page.addInitScript(()=>{
   window.__streams=[];window.__sockets=[];window.__sent=[];window.__intervals=[];
   let now=2000000000000;Date.now=()=>now;
   window.__advance=ms=>{now+=ms;};
   window.setInterval=(callback,ms)=>{window.__intervals.push({callback,ms});return window.__intervals.length;};
   window.clearInterval=()=>{};
   class Stream{
    static CONNECTING=0;static OPEN=1;static CLOSED=2;
    constructor(){this.readyState=0;window.__streams.push(this);}
    open(){this.readyState=1;this.onopen?.(new Event("open"));}
    emit(value){this.onmessage?.({data:JSON.stringify(value)});}
    close(){this.readyState=2;}
    fail(){this.readyState=2;this.onerror?.(new Event("error"));}
   }
   class Socket{
    static CONNECTING=0;static OPEN=1;static CLOSED=3;
    constructor(){this.readyState=0;window.__sockets.push(this);}
    open(){this.readyState=1;this.onopen?.(new Event("open"));}
    emit(value){this.onmessage?.({data:JSON.stringify(value)});}
    send(value){window.__sent.push(JSON.parse(value));}
    close(){this.readyState=3;this.onclose?.(new Event("close"));}
   }
   window.EventSource=Stream;window.WebSocket=Socket;
   window.fetch=async url=>{
    let body={};
    if(String(url).includes("/timeline"))body={timeline:[]};
    if(String(url).includes("/resources"))body={gpu:{vram_used_mb:1}};
    if(String(url).includes("/health"))body={ok:true,uptime_s:1};
    return new Response(JSON.stringify(body),{status:200,headers:{"content-type":"application/json"}});
   };
  });
  await page.goto(origin+"/",{waitUntil:"load"});
  await page.waitForFunction(()=>window.__fixtureReady&&window.__streams.length&&window.__sockets.length);
  const observed=await page.evaluate(async()=>{
   const stream=window.__streams[0],socket=window.__sockets[0];
   stream.open();socket.open();
   const both=event=>{stream.emit(event);socket.emit(event);};
   const ts=Date.now()/1000;
   both({event:"LLMStarted",ts});
   both({event:"LLMToken",ts:ts+.01,token:"fixture-token"});
   const tokens=window.__snapshot().tokens;
   both({event:"VoiceLoopComplete",ts:ts+.02,transcript:"synthetic request",response:"synthetic reply",latency:10});
   const turns=window.__snapshot().turns;
   stream.emit({event:"avatar_state",ts:ts+.04,mode:"listening",persona:"moonlight",mouth:0});
   socket.emit({event:"avatar_state",ts:ts+.03,mode:"thinking",persona:"zero_two",mouth:0});
   const avatar=window.__snapshot();
   window.__sendControl();
   socket.emit({event:"_keepalive",ts:ts+.05});
   stream.fail();window.__advance(9001);
   await Promise.all(window.__intervals.filter(row=>row.ms===2000).map(row=>row.callback()));
   return {tokens,turns,avatar,sseLost:window.__snapshot(),sent:window.__sent};
  });
  await page.waitForFunction(()=>window.__streams.length>=2,undefined,{timeout:5000});
  const reconnected=await page.evaluate(()=>{window.__streams.at(-1).open();return window.__snapshot();});
  const cases=[
   {case:"one_token_per_server_event",ok:observed.tokens==="fixture-token"},
   {case:"one_turn_per_server_event",ok:observed.turns===1},
   {case:"older_duplicate_ws_avatar_does_not_revert_sse",ok:observed.avatar.persona==="moonlight"&&observed.avatar.phase==="LISTENING"},
   {case:"ws_control_remains_available",ok:observed.sent.length===1&&observed.sent[0].type==="stop_tts"},
   {case:"sse_loss_is_offline_even_if_ws_open",ok:observed.sseLost.online===false&&observed.sseLost.wsConnected===true},
   {case:"sse_reconnect_restores_online",ok:reconnected.online===true&&reconnected.wsConnected===true},
  ];
  const receipt={ok:cases.every(row=>row.ok)&&!errors.length&&!unexpected.length,normal_sandbox:true,
   production_requests:0,source_sha256:crypto.createHash("sha256").update(fs.readFileSync(path.join(__dirname,"src/net/ws.ts"))).digest("hex"),
   observed,cases,errors,unexpected_requests:unexpected};
  if(process.env.STARLIGHT_RECEIPT)fs.writeFileSync(process.env.STARLIGHT_RECEIPT,JSON.stringify(receipt,null,2)+"\n");
  console.log(JSON.stringify(receipt,null,2));if(!receipt.ok)process.exitCode=1;
 }finally{
  if(browser)await browser.close();
  await new Promise(done=>server.close(done));
 }
})().catch(error=>{console.error(error);process.exitCode=1;});
