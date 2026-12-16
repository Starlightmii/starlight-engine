"""Typed adapter to the selected TTS behavior API; no arbitrary URL or path."""
from __future__ import annotations
import json,urllib.request,urllib.error
from speech_behavior import validate

def command(args,persona):
    from tts_endpoints import get_tts_config
    action=args["action"]
    voice="zero_two" if persona in ("zero_two","mi") else "moonlight"
    endpoint=get_tts_config()["base_url"].rstrip("/")
    payload=None
    if action=="voice_behavior":
        values={k:args[k] for k in ("emotion","delivery") if k in args}
        if "speed_percent" in args:values["speed"]=args["speed_percent"]/100
        try:values=validate(values,defaults=True)
        except ValueError:return {"error":"Invalid voice behavior settings","execution_started":False}
        if not values:return {"error":"No behavior change requested","execution_started":False}
        payload={"voice":voice,**values}
    elif action=="voice_behavior_reset":payload={"voice":voice,"reset":True}
    elif action!="voice_behavior_status":return {"error":"Unknown behavior action","execution_started":False}
    req=urllib.request.Request(endpoint+"/behavior",data=json.dumps(payload).encode() if payload is not None else None,headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=4) as response:
            d=json.loads(response.read(65536))
        if action=="voice_behavior_status":
            current=d.get("defaults",{}).get(voice)
            if not isinstance(current,dict):raise ValueError("missing capability")
        else:
            current=d.get("current")
            if d.get("ok") is not True or d.get("voice")!=voice or not isinstance(current,dict):raise ValueError("unconfirmed")
            if action=="voice_behavior" and any(current.get(k)!=v for k,v in values.items()):raise ValueError("unconfirmed")
            if action=="voice_behavior_reset" and ("speed" in current or current.get("delivery")!="conversational" or current.get("emotion") not in ("auto","neutral")):raise ValueError("unconfirmed")
        verified=validate(current,defaults=True)
        return {"status":"ok","verified":True,"voice":voice,"behavior":verified,"persistence":d.get("persistence","process")}
    except Exception:
        return {"error":"Selected TTS behavior API did not confirm the request","execution_started":payload is not None,"outcome":"unconfirmed" if payload is not None else "unavailable"}
