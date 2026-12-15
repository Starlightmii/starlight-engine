import {useSyncExternalStore} from "react";
import {settingsRequest, object, text, cleanError, type Obj} from "./settingsTransport";

export const POLL_MS=2000, STALE_MS=6000;
export type FeedStatus="loading"|"live"|"stale"|"disconnected";
export type Telemetry={instance_id?:string;sequence?:number;generated_at?:string};
export type FeedState<T>={data:T|null;status:FeedStatus;receivedAt:number;error:string;telemetry:Telemetry;
 mutation:{pending:boolean;message:string;error:boolean;scope:string}};
export function readTelemetry(raw:unknown):Telemetry {
 const t=object(object(raw).telemetry);
 return {instance_id:typeof t.instance_id==="string"?t.instance_id:undefined,
  sequence:typeof t.sequence==="number"&&Number.isFinite(t.sequence)?t.sequence:undefined,
  generated_at:typeof t.generated_at==="string"?t.generated_at:undefined};
}
export function telemetryOlder(next:Telemetry,last:Telemetry) {
 return !!next.instance_id && next.instance_id===last.instance_id
  && next.sequence!==undefined && last.sequence!==undefined && next.sequence<last.sequence;
}
function sampledAge(meta:Telemetry,receivedAt:number) {
 const generated=meta.generated_at?Date.parse(meta.generated_at):NaN;
 return Math.max(Date.now()-receivedAt,Number.isFinite(generated)?Date.now()-generated:0);
}
export function createFeed<T>(path:string,parse:(raw:unknown)=>T) {
 let state:FeedState<T>={data:null,status:"loading",receivedAt:0,error:"",telemetry:{},mutation:{pending:false,message:"",error:false,scope:""}};
 const listeners=new Set<()=>void>();
 let timer:ReturnType<typeof setTimeout>|undefined,clock:ReturnType<typeof setInterval>|undefined;
 let active:AbortController|null=null,serial=0,epoch=0,writes=0;
 const publish=(next:FeedState<T>)=>{state=next;listeners.forEach(listener=>listener());};
 const age=()=>{
  if(state.data && state.status==="live" && sampledAge(state.telemetry,state.receivedAt)>STALE_MS)
   publish({...state,status:"stale"});
 };
 const schedule=()=>{
  clearTimeout(timer);
  if(listeners.size && !writes && !document.hidden)timer=setTimeout(()=>void refresh().catch(()=>{}),POLL_MS);
 };
 const accept=(raw:unknown):T=>{
  const value=parse(raw),meta=readTelemetry(raw);
  if(telemetryOlder(meta,state.telemetry) && state.data)return state.data;
  const receivedAt=Date.now();
  publish({...state,data:value,telemetry:meta,receivedAt,error:"",status:sampledAge(meta,receivedAt)>STALE_MS?"stale":"live"});
  return value;
 };
 const refresh=async():Promise<T>=>{
  const ticket=++serial,version=epoch;
  clearTimeout(timer);active?.abort();
  const controller=new AbortController();active=controller;
  try {
   const raw=await settingsRequest(path,undefined,{signal:controller.signal,timeoutMs:3500});
   if(ticket!==serial || version!==epoch)throw new Error("A newer settings update replaced this read.");
   return accept(raw);
  }catch(error){
   if(ticket===serial && version===epoch)publish({...state,status:"disconnected",error:cleanError(error)});
   throw error;
  }finally{
   if(ticket===serial){active=null;schedule();}
  }
 };
 const resume=()=>{
  age();
  clearTimeout(timer);
  if(!document.hidden && !writes && !active)void refresh().catch(()=>{});
 };
 const subscribe=(listener:()=>void)=>{
  listeners.add(listener);
  if(listeners.size===1){
   document.addEventListener("visibilitychange",resume);window.addEventListener("focus",resume);
   clock=setInterval(age,1000);resume();
  }
  return()=>{
   listeners.delete(listener);
   if(!listeners.size){
    clearTimeout(timer);clearInterval(clock);++serial;active?.abort();active=null;
    document.removeEventListener("visibilitychange",resume);window.removeEventListener("focus",resume);
   }
  };
 };
 return {subscribe,getSnapshot:()=>state,refresh,accept,
  beginWrite:(message="Saving…",scope="")=>{
   if(writes)return false;
   writes=1;epoch++;serial++;clearTimeout(timer);active?.abort();active=null;
   publish({...state,mutation:{pending:true,message,error:false,scope}});return true;
  },
  endWrite:(message="",error=false)=>{
   writes=0;publish({...state,mutation:{pending:false,message,error,scope:state.mutation.scope}});
   if(listeners.size)void refresh().catch(()=>{});
  },
 };
}
export type Target="local"|"cloud";
export type Mode="local"|"omni"|"both";
export type Check={checked_at?:number|string;ok?:boolean;error:string;message:string};
export type Item={base_url:string;model:string;configured_model:string;key_configured?:boolean;state:string;last_test:Check|null};
export type ProviderSnapshot={mode:Mode;active:{provider:string;model:string;state:string;agent_mode:string};providers:Record<Target,Item>;last_request:Obj};
export const MODES:Record<Mode,string>={local:"Local",omni:"Cloud",both:"Cloud → local fallback"};
export function parseProviders(raw:unknown):ProviderSnapshot {
 const d=object(raw),active=object(d.configured || d.active),providers=object(d.providers),config=object(d.config);
 if(!["local","omni","both"].includes(String(d.mode)) || !d.config || !providers.local || !providers.cloud)
  throw new Error("Provider settings are unavailable from this engine.");
 const item=(target:Target):Item=>{
  const p=object(providers[target]),t=object(p.last_test);
  const configured=config[target+"_model"] ?? p.configured_model ?? p.model;
  return {base_url:typeof p.base_url==="string"?p.base_url:"",model:typeof p.model==="string"?p.model:"",
   configured_model:typeof configured==="string"?configured:"",
   key_configured:typeof p.key_configured==="boolean"?p.key_configured:undefined,state:text(p.state,"Unknown"),
   last_test:p.last_test&&typeof p.last_test==="object"?{checked_at:typeof t.checked_at==="number"||typeof t.checked_at==="string"?t.checked_at:undefined,
    ok:typeof t.ok==="boolean"?t.ok:undefined,error:text(object(t.error).message||t.error),message:text(t.message)}:null};
 };
 return {mode:d.mode as Mode,active:{provider:text(active.provider,"Unknown"),model:text(active.display_model||active.model,"Unknown"),
  state:text(active.state,"Not tested"),agent_mode:text(active.agent_mode)},
  providers:{local:item("local"),cloud:item("cloud")},last_request:object(d.last_request)};
}
export const providerFeed=createFeed("/providers",parseProviders);
export const configFeed=createFeed<Obj>("/config",raw=>{
 const value=object(raw);
 if(!Object.keys(value).length || value.error)throw new Error("Voice settings are unavailable from this engine.");
 return value;
});
export type VoicePersona="moonlight"|"zero_two";
export async function savePersona(persona:VoicePersona):Promise<{ok:boolean;message:string}> {
 if(persona!=="moonlight" && persona!=="zero_two")return {ok:false,message:"Choose a supported persona."};
 if(!configFeed.beginWrite("Saving persona…","persona"))
  return {ok:false,message:"Another voice settings request is in progress…"};
 let ok=false,message="";
 try {
  const result=await settingsRequest("/config",{persona}),changed=object(result.changed);
  if(result.ok!==true || result.status!=="ok" || result.persisted!==true || changed.persona!==persona
     || Object.keys(object(result.errors)).length || Object.keys(changed).some(key=>key.endsWith("_error")))
   throw new Error(text(result.error,"The engine did not confirm and persist this persona. Refresh saved settings before retrying."));
  const current=await configFeed.refresh();
  if(current.persona!==persona)
   throw new Error("The current persona differs from the requested change. Refresh before retrying.");
  message=(persona==="zero_two"?"Zero Two":"Moonlight")+" persona saved and confirmed.";
  ok=true;
 }catch(error){message=cleanError(error);}
 finally{configFeed.endWrite(message,!ok);}
 return {ok,message};
}
export const voiceStatsFeed=createFeed<Obj>("/stats",raw=>{
 const value=object(raw);
 if(!Object.keys(value).length || value.error)throw new Error("Voice telemetry is unavailable from this engine.");
 return value;
});
export function useVoiceStatsFeed(){return useSyncExternalStore(voiceStatsFeed.subscribe,voiceStatsFeed.getSnapshot,voiceStatsFeed.getSnapshot);}
export function useProviderFeed(){return useSyncExternalStore(providerFeed.subscribe,providerFeed.getSnapshot,providerFeed.getSnapshot);}
export function useConfigFeed(){return useSyncExternalStore(configFeed.subscribe,configFeed.getSnapshot,configFeed.getSnapshot);}
export function feedLabel<T>(feed:FeedState<T>) {
 const label={loading:"Loading",live:"Live",stale:"Stale",disconnected:"Disconnected"}[feed.status];
 return label+(feed.receivedAt?" · last confirmed "+new Date(feed.receivedAt).toLocaleTimeString():" · no confirmed data");
}
