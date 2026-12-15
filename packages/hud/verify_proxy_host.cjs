/* Exercise the actual production proxy against an isolated upstream. */
const assert = require("node:assert/strict");
const { createServer, request } = require("node:http");
const { createServer: netServer } = require("node:net");
const { once } = require("node:events");
const { spawn } = require("node:child_process");

async function listen(server) {
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  return server.address().port;
}
async function call(port, path, host, origin, options = {}) {
  return await new Promise((resolve,reject)=>{
    const headers = {};
    if (host !== null) headers.Host=host;
    if (origin) headers.Origin=origin;
    if (options.token) headers["X-Starlight-Control"]=options.token;
    const req=request({hostname:"127.0.0.1",port,path,headers,method:options.method || "GET",setHost:false},res=>{
      let body="";
      res.setEncoding("utf8");
      res.on("data",chunk=>body+=chunk);
      res.on("end",()=>resolve({status:res.statusCode,body}));
    });
    req.on("error",reject);req.end();
  });
}
(async()=>{
  const hits=[];
  const upstream=createServer((req,res)=>{
    hits.push({path:req.url,origin:req.headers.origin,token:req.headers["x-starlight-control"],method:req.method});
    res.writeHead(200,{"Content-Type":"application/json"});
    res.end(JSON.stringify({fixture:true,origin:req.headers.origin || null}));
  });
  const upstreamPort=await listen(upstream);
  const placeholder=netServer();
  const port=await listen(placeholder);
  await new Promise(done=>placeholder.close(done));
  const child=spawn(process.execPath,["server.mjs"],{cwd:__dirname,
    env:{...process.env,HOLO_PORT:String(port),HOLO_LOOP_PORT:String(upstreamPort)},
    stdio:["ignore","ignore","inherit"]});
  try {
    for(let n=0;n<60;n++) {
      try { if((await call(port,"/loop/permissions","localhost:"+port)).status===200) break; } catch {}
      if(child.exitCode!==null) throw new Error("Proxy preview failed");
      await new Promise(done=>setTimeout(done,100));
    }
    for(const host of ["localhost:"+port,"127.0.0.1:"+port,"[::1]:"+port,"127.0.0.2:"+port]) {
      assert.equal((await call(port,"/loop/permissions",host)).status,200);
    }
    const before=hits.length;
    for(const path of ["/loop/providers","/loop/providers/config","/loop/providers/test","/loop/permissions","/loop/approvals","/loop/approvals/decision","/loop/config","/loop/chat","/loop/tools?q=fixture"]) {
      for(const host of ["attacker.example","localhost.attacker.example","127.0.0.1.attacker.example","localhost:bad",null]) {
        const result=await call(port,path,host);
        assert.ok(result.status===403 || result.status===400, host+" should be denied");
      }
    }
    assert.equal(hits.length,before,"Denied requests must never reach the engine");
    const preserved=await call(port,"/loop/permissions","localhost:"+port,"http://attacker.example");
    assert.equal(JSON.parse(preserved.body).origin,"http://attacker.example","Do not strip Origin before the engine's own authorization");
    for(const path of ["/loop/providers/config","/loop/providers/test","/loop/config"]) {
      const beforeMutation=hits.length;
      const response=await call(port,path,"localhost:"+port,"http://localhost:"+port,{method:"POST",token:"fixture-fresh-control"});
      assert.equal(response.status,200);
      assert.equal(hits.length,beforeMutation+1);
      assert.deepEqual(hits.at(-1),{path:path.replace("/loop",""),origin:"http://localhost:"+port,token:"fixture-fresh-control",method:"POST"});
      const rejected=await call(port,path,"attacker.example","http://attacker.example",{method:"POST",token:"fixture-fresh-control"});
      assert.equal(rejected.status,403);
      assert.equal(hits.length,beforeMutation+1,"A foreign authority must not forward control POSTs");
    }
    console.log("PROXY HOST PASS · loopback authorities, rejected rebinding/missing Host, protected routes, preserved Origin");
  } finally {
    if(child.exitCode===null) child.kill();
    await new Promise(done=>upstream.close(done));
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
