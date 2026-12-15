import {useEffect,useRef,useState} from "react";
import {settingsRequest,object,text,cleanError,type Obj} from "./settingsTransport";
import {providerFeed,useProviderFeed,feedLabel,MODES,parseProviders,type ProviderSnapshot as Snapshot,type Item,type Target,type Mode} from "./providerFeed";
import "./provider-settings.css";
export {settingsRequest} from "./settingsTransport";
type Draft={mode:Mode;base_url:string;model:string;api_key:string;clear_key:boolean};
function draftFor(snapshot:Snapshot,target:Target):Draft {
 return {mode:snapshot.mode,base_url:snapshot.providers[target].base_url,model:snapshot.providers[target].configured_model,api_key:"",clear_key:false};
}
function sameConfiguration(a:Snapshot,b:Snapshot,target:Target) {
 return a.mode===b.mode && a.providers[target].base_url===b.providers[target].base_url
  && a.providers[target].configured_model===b.providers[target].configured_model
  && a.providers[target].key_configured===b.providers[target].key_configured;
}
function connection(item:Item) {
 if(!item.last_test)return "Not tested"+(["error","unconfigured"].includes(item.state)?" · "+item.state:"");
 return (item.last_test.ok===true?"Test passed":"Test failed")
  +(item.last_test.error?" · "+item.last_test.error:item.last_test.message?" · "+item.last_test.message:"");
}
function checkedAt(value:number|string|undefined) {
 if(value===undefined)return "Never";
 const date=new Date(typeof value==="number"?value*1000:value);
 return Number.isFinite(date.getTime())?date.toLocaleString():"Unknown";
}

function canonicalBase(value:string) {
 const url=new URL(value.trim());
 let path=url.pathname.replace(/\/+$/,"");
 for(const suffix of ["/chat/completions","/models"])if(path.endsWith(suffix)){
  path=path.slice(0,-suffix.length).replace(/\/+$/,"");break;
 }
 return url.origin+(path || "/v1");
}
function saveConfirmed(payload:Obj,result:Obj,saved:Snapshot) {
 const target=payload.provider as Target,item=saved.providers[target];
 if(!item || result.ok!==true || result.error || result.persisted===false || (result.status && result.status!=="ok"))return false;
 try {
  return saved.mode===payload.mode && item.configured_model===payload.model
   && canonicalBase(item.base_url)===canonicalBase(String(payload.base_url))
   && (!payload.api_key || item.key_configured===true)
   && (!payload.clear_key || item.key_configured===false);
 }catch{return false;}
}
export default function ProviderSettings() {
 const feed=useProviderFeed(),snapshot=feed.data;
 const [target,setTarget]=useState<Target>("cloud");
 const [base,setBase]=useState<Snapshot|null>(null);
 const [draft,setDraft]=useState<Draft>({mode:"local",base_url:"",model:"",api_key:"",clear_key:false});
 const [requestBusy,setBusy]=useState(false),[message,setMessage]=useState("Loading saved provider settings…"),[error,setError]=useState(false);
 const busy=requestBusy || feed.mutation.pending;
 const dirty=!!base && (draft.mode!==base.mode || draft.base_url.trim()!==base.providers[target].base_url
  || draft.model.trim()!==base.providers[target].configured_model || !!draft.api_key || draft.clear_key);
 const current=useRef({dirty,busy,target});current.current={dirty,busy,target};
 const initialized=useRef(false);
 const apply=(value:Snapshot,selected:Target=target)=>{setBase(value);setDraft(draftFor(value,selected));};
 useEffect(()=>{
  if(!snapshot)return;
  if(!initialized.current){
   initialized.current=true;setBase(snapshot);setDraft(draftFor(snapshot,current.current.target));setMessage("Loaded saved settings.");
  } else if(!current.current.dirty && !current.current.busy){
   setBase(snapshot);setDraft(draftFor(snapshot,current.current.target));
  }
 },[snapshot]);
 useEffect(()=>{
  if(feed.mutation.message){setMessage(feed.mutation.message);setError(feed.mutation.error);}
 },[feed.mutation]);
 const changedElsewhere=!!snapshot && !!base && dirty && !sameConfiguration(snapshot,base,target);
 const refresh=async()=>{
  setBusy(true);setError(false);
  try{apply(await providerFeed.refresh());setMessage("Loaded saved settings.");}
  catch(e){setMessage(cleanError(e));setError(true);}
  finally{setBusy(false);}
 };
 const chooseTarget=(value:Target)=>{
  setTarget(value);
  if(snapshot){setBase(snapshot);setDraft({...draftFor(snapshot,value),mode:draft.mode});}
  setMessage("Editing saved "+value+" settings. No change has been sent.");setError(false);
 };
 const save=async()=>{
  if(!snapshot || busy || !dirty)return;
  if(!draft.base_url.trim() || !draft.model.trim()){setError(true);setMessage("Provide an API base URL and a model ID.");return;}
  if(draft.api_key.trim() && draft.clear_key){setError(true);setMessage("Choose key replacement or removal, not both.");return;}
  const secret=draft.api_key.trim();
  const payload:Obj={provider:target,mode:draft.mode,base_url:draft.base_url.trim(),model:draft.model.trim()};
  if(secret)payload.api_key=secret;
  if(draft.clear_key)payload.clear_key=true;
  if(!providerFeed.beginWrite("Saving…"))return;
  setDraft(d=>({...d,api_key:""}));setBusy(true);setError(false);setMessage("Saving…");
  let outcome="",failed=false;
  try{
   const result=await settingsRequest("/providers/config",payload);
   if(result.ok!==true)throw new Error(cleanError(typeof result.error==="string"?result.error:"The engine did not save these settings.",secret));
   const confirmed=parseProviders(result.settings);
   const current=providerFeed.accept(result.settings);
   if(!saveConfirmed(payload,result,confirmed))throw new Error("The engine returned different saved settings. Refresh before retrying.");
   apply(current);
   outcome="Saved. Connection status is shown separately; test the saved settings when ready.";
  }catch(e){failed=true;outcome=cleanError(e,secret);}
  finally{setBusy(false);setMessage(outcome);setError(failed);providerFeed.endWrite(outcome,failed);}
 };
 const test=async()=>{
  if(!snapshot || busy || dirty || !providerFeed.beginWrite("Testing saved "+target+" settings…"))return;
  setBusy(true);setError(false);setMessage("Testing saved "+target+" settings…");
  let outcome="",failed=false;
  try{
   const result=await settingsRequest("/providers/test",{provider:target});
   apply(providerFeed.accept(result.settings));
   const detail=object(result.test),passed=result.ok===true;
   failed=!passed;outcome=passed?"Connection test passed.":"Connection test failed: "+text(object(detail.error).message||detail.error||detail.message,"See saved test status.");
  }catch(e){failed=true;outcome=cleanError(e);}
  finally{setBusy(false);setMessage(outcome);setError(failed);providerFeed.endWrite(outcome,failed);}
 };
 const item=snapshot?.providers[target],available=!!snapshot && feed.status==="live";
 return <section className="provider-settings" aria-label="Model and provider settings">
  <header><h2>Model settings</h2><button type="button" onClick={refresh} disabled={busy}>Refresh</button></header>
  <p className="provider-help" data-testid="provider-feed-status" role="status">{feedLabel(feed)}</p>
  {feed.status==="disconnected" && <p className="provider-message error">Provider settings disconnected. {snapshot?"Showing the last confirmed selection.":"No saved selection is available."}</p>}
  {feed.status==="stale" && <p className="provider-message error">Provider data is stale. Showing the last confirmed selection.</p>}
  <dl className="provider-state">
   <dt>Requested mode</dt><dd>{snapshot?MODES[snapshot.mode]:"Unavailable"}</dd>
   <dt>Effective route (next turn)</dt><dd>{snapshot?.active.provider || "Unknown"}</dd>
   <dt>Configured model</dt><dd>{snapshot?.active.model || "Unknown"}</dd>
   <dt>{target==="cloud"?"Cloud":"Local"} API key</dt><dd>{item?.key_configured===true?"Configured":item?.key_configured===false?"Not set":"Unknown"}</dd>
   <dt>Connection</dt><dd>{item?connection(item):"Unknown"}</dd>
   <dt>Last check</dt><dd>{checkedAt(item?.last_test?.checked_at)}</dd>
  </dl>
  <details className="provider-editor">
   <summary>Configure provider and model</summary>
   <form onSubmit={event=>{event.preventDefault();void save();}}>
    <label>Requested mode<select aria-label="Requested mode" value={draft.mode} disabled={busy || !snapshot}
     onChange={event=>setDraft(d=>({...d,mode:event.target.value as Mode}))}>
     {Object.entries(MODES).map(([value,label])=><option key={value} value={value}>{label}</option>)}
    </select></label>
    <label>Edit provider<select aria-label="Edit provider" value={target} disabled={busy || !snapshot}
     onChange={event=>chooseTarget(event.target.value as Target)}><option value="cloud">Cloud</option><option value="local">Local</option></select></label>
    <label>API base URL<input aria-label="API base URL" value={draft.base_url} disabled={busy || !snapshot}
     spellCheck={false} autoCapitalize="none" onChange={event=>setDraft(d=>({...d,base_url:event.target.value}))} placeholder="https://provider.example/v1"/></label>
    <label>Model ID<input aria-label="Model ID" value={draft.model} disabled={busy || !snapshot}
     spellCheck={false} autoCapitalize="none" onChange={event=>setDraft(d=>({...d,model:event.target.value}))} placeholder="Exact API model ID; local also accepts auto"/></label>
    <label>Replace API key<input aria-label="Replace API key" type="password" autoComplete="new-password" value={draft.api_key}
     disabled={busy || !snapshot} spellCheck={false} onChange={event=>setDraft(d=>({...d,api_key:event.target.value}))} placeholder="Blank keeps the saved key"/></label>
    <label className="provider-checkbox"><input type="checkbox" checked={draft.clear_key} disabled={busy || !snapshot}
     onChange={event=>setDraft(d=>({...d,clear_key:event.target.checked}))}/>Remove the saved key for this provider</label>
    <p className="provider-help">Cloud → local fallback uses cloud first and falls back only before any tool runs.
     Saving configures the next turn; it does not prove a connection.</p>
    {changedElsewhere && <p className="provider-message">Settings changed elsewhere; your draft is kept.</p>}
    <div className="provider-actions">
     <button type="submit" disabled={busy || !available || !dirty}>Save provider settings</button>
     <button type="button" disabled={busy || !available || dirty} onClick={test}>Test saved settings</button>
    </div>
    {dirty && <p className="provider-help">Unsaved changes. Save before testing.</p>}
   </form>
  </details>
  <p className={"provider-message"+(error?" error":"")} role={error?"alert":"status"}>{message}</p>
 </section>;
}
