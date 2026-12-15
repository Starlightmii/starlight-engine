import {useEffect,useState} from "react";
import {settingsRequest,object,type Obj} from "./settingsTransport";
import {configFeed,useConfigFeed,feedLabel} from "./providerFeed";
const rows=[
 ["voice_loop","Voice assistant"],["chat_speak","Chat audio replies"],["listen_all","Listen to every utterance"],
 ["llm_reasoning","Model reasoning"],["asr_streaming","Streaming speech recognition"],["vad.enabled","Voice activity detection"],
 ["aec.enabled","Echo cancellation"],["backchannel.enabled","Backchannels"],["predict","Proactive replies"],
] as const;
const read=(raw:Obj,path:string):unknown=>path.split(".").reduce<unknown>((v,k)=>object(v)[k],raw);
const payloadFor=(path:string,value:boolean):Obj=>{
 const keys=path.split(".");return keys.length===1?{[path]:value}:{[keys[0]]:{[keys[1]]:value}};
};
function confirmed(raw:Obj,key:string,value:boolean){
 const changed=object(raw.changed);
 return raw.ok!==false && !raw.error && raw.persisted!==false && (!raw.status || raw.status==="ok")
  && !Object.keys(changed).some(k=>k.endsWith("_error")) && (changed[key]===value || read(changed,key)===value);
}
export default function PipelineSettings(){
 const feed=useConfigFeed(),saved=feed.data || {};
 const [requestBusy,setBusy]=useState(false),[message,setMessage]=useState(""),[error,setError]=useState(false);
 const busy=requestBusy || feed.mutation.pending;
 useEffect(()=>{
  if(feed.mutation.message){setMessage(feed.mutation.message);setError(feed.mutation.error);}
 },[feed.mutation]);
 const refresh=async()=>{
  setBusy(true);setError(false);
  try{await configFeed.refresh();setMessage("Loaded saved voice settings.");}
  catch(e){setMessage(String(e instanceof Error?e.message:e));setError(true);}
  finally{setBusy(false);}
 };
 const update=async(key:string,value:boolean)=>{
  if(busy || !configFeed.beginWrite("Saving…"))return;
  setBusy(true);setError(false);setMessage("Saving…");
  let outcome="",failed=false;
  try{
   const result=await settingsRequest("/config",payloadFor(key,value));
   if(!confirmed(result,key,value))throw new Error(typeof result.error==="string"?result.error:"The engine did not confirm this change. Refresh saved settings.");
   const current=await configFeed.refresh();
   if(read(current,key)!==value)throw new Error("The saved value differs from the requested change.");
   outcome="Saved and confirmed.";
  }catch(e){outcome=String(e instanceof Error?e.message:e).slice(0,300);failed=true;}
  finally{setBusy(false);setMessage(outcome);setError(failed);configFeed.endWrite(outcome,failed);}
 };
 const agentMode=read(saved,"llm.agent_mode") || read(saved,"execution.agent_mode");
 return <section className="provider-settings" aria-label="Voice settings">
  <header><h2>Voice settings</h2><button type="button" onClick={refresh} disabled={busy}>Refresh</button></header>
  <p className="provider-help" data-testid="voice-feed-status">{feedLabel(feed)}</p>
  <details className="provider-editor"><summary>Configure voice pipeline</summary>
   <div className="provider-toggles">{rows.map(([key,label])=>{
    const value=read(saved,key),legacyOnly=key==="predict" && agentMode==="universal";
    return <label className="provider-toggle" key={key}><span>{label}</span>
     <input type="checkbox" aria-label={label} checked={value===true}
      disabled={busy || feed.status!=="live" || typeof value!=="boolean" || legacyOnly}
      onChange={event=>void update(key,event.target.checked)}/>
     {legacyOnly?<small>Legacy runtime only</small>:typeof value!=="boolean" && <small>Not reported</small>}
    </label>;
   })}</div>
   <p className="provider-help">Values come from the running voice engine. Listening to every utterance bypasses wake words.</p>
  </details>
  {(message || feed.status==="disconnected") && <p className={"provider-message"+(error?" error":"")} role={error?"alert":"status"}>
   {message || "Voice settings disconnected. Showing the last confirmed values."}</p>}
 </section>;
}
