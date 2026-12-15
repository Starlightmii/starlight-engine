"""Two-stage, read-only function call and grounded natural-language answer."""
import json
import logging
from datetime import datetime
from . import tools,activity,self_control
import local_inference as L

log=logging.getLogger(__name__)

def answer(url,messages,schemas,path,budget=320):
    with L.session(url):
        return _answer(url, messages, schemas, path, budget)

def _answer(url,messages,schemas,path,budget=320):
    epoch=self_control.epoch()
    request=L.prepare(url,messages,192,False,tools=schemas)
    request.update(stream=False,tool_choice="auto",temperature=0.2)
    response=L._json(url,request,timeout=25)
    msg=response["choices"][0]["message"]
    calls=msg.get("tool_calls")
    if not isinstance(calls,list) or not calls or len(calls)>3:
        return None
    allowed={s["function"]["name"] for s in schemas}
    valid=[]
    results=[]
    ids=set()
    # A terminal plan is one proposal, not an agent loop or an execution.
    if "terminal_plan" in allowed and len(calls)!=1:
        raise L.LocalInferenceError("Expected a single terminal proposal")
    for call in calls:
        if self_control.interrupted(epoch):
            activity.mark("cancelled","Assistant entered sleep mode")
            return "Task paused because the assistant went to sleep."
        if not isinstance(call,dict):
            raise L.LocalInferenceError("Malformed tool call")
        f=call.get("function") or {}
        name=f.get("name")
        ident=call.get("id")
        if name not in allowed or not isinstance(ident,str) or not ident or ident in ids:
            raise L.LocalInferenceError("Unknown or invalid tool call")
        ids.add(ident)
        try:
            args=json.loads(f.get("arguments","{}"))
        except (ValueError,TypeError):
            args=None
        with activity.tool(name.replace("_"," ")) as step:
            value=tools.execute(name,args,allowed,path)
            if value.get("kind")=="approval":step["status"]="approval"
            elif "error" in value:step["status"]="error"
        log.info("Read-only tool %s: %s",name,"error" if "error" in value else "completed")
        valid.append({"id":ident,"type":"function","function":{"name":name,"arguments":json.dumps(args)}})
        results.append({"role":"tool","tool_call_id":ident,"name":name,"content":json.dumps(value,ensure_ascii=False)})
    # Direct numerical/clock requests have authoritative structured values.
    # Rendering them deterministically avoids hallucinated digits or AM/PM.
    if len(results)==1:
        result=json.loads(results[0]["content"])
        name=results[0]["name"]
        if name=="terminal_plan":
            from desktop.terminal import render
            if result.get("kind")=="approval":
                return render(result)
            return "The command proposal was rejected. Use a single ordinary Linux command."
        if name=="get_time" and "local_time" in result:
            now=datetime.fromisoformat(result["local_time"])
            return now.strftime("It is %I:%M %p on %A, %B %d, %Y.").replace("It is 0","It is ")
        if name=="calculator" and "value" in result:
            expr=json.loads(valid[0]["function"]["arguments"])["expression"]
            value=result["value"]
            return f"The result of {expr} is {value}."
        if "error" in result:
            return f"I couldn't complete the {name.replace('_',' ')} lookup. Please try again."
    transcript=request["messages"]+[{"role":"assistant","content":"","tool_calls":valid}]+results
    capacity=L.context_size(url)
    budget=min(budget,capacity//4)
    n=L.count_tokens(url,transcript,False,schemas)
    while n+budget+64>capacity and len(transcript)>len(results)+3:
        if transcript[1]["role"]!="user" or transcript[2]["role"]!="assistant" or transcript[2].get("tool_calls"):
            break
        del transcript[1:3]
        n=L.count_tokens(url,transcript,False,schemas)
    if n+budget+64>capacity:
        raise L.ContextOverflow("Tool output exceeds context")
    follow={"model":request["model"],"messages":transcript,"tools":schemas,"tool_choice":"none",
            "stream":False,"max_tokens":budget,"temperature":0.5,"top_p":0.95,"min_p":0.0,
            "chat_template_kwargs":{"enable_thinking":False}}
    activity.stage("answering","Summarizing tool results")
    reply=L._json(url,follow,timeout=30)
    content=L.final_text(reply["choices"][0]["message"].get("content"))
    if not content:
        raise L.LocalInferenceError("No final answer after tool call")
    return content
