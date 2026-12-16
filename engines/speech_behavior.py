"""Logical speech behavior metadata; never executable instructions."""
from __future__ import annotations
import math,re

EMOTIONS=("neutral","warm","happy","playful","curious","concerned","serious","excited")
DELIVERIES=("conversational","measured","soft","brisk")
EMOTION_ALIASES={"sad":"concerned","fearful":"concerned","angry":"serious","disgusted":"serious","surprised":"excited"}
DELIVERY_ALIASES={"normal":"conversational","slow":"measured","fast":"brisk"}
MULTIPLIERS={"conversational":1.0,"measured":.82,"soft":.90,"brisk":1.18}
TAG=re.compile(r"^\s*\[([a-z_]+)\]\s*",re.I)

def emotion(value,*,allow_auto=False):
    if not isinstance(value,str):raise ValueError("emotion must be a string")
    value=value.strip().lower()
    value=EMOTION_ALIASES.get(value,value)
    if value not in EMOTIONS and not (allow_auto and value=="auto"):raise ValueError("unsupported emotion")
    return value

def delivery(value):
    if not isinstance(value,str):raise ValueError("delivery must be a string")
    value=value.strip().lower()
    value=DELIVERY_ALIASES.get(value,value)
    if value not in DELIVERIES:raise ValueError("unsupported delivery")
    return value

def number(value,lo,hi):
    if type(value) not in (int,float) or not math.isfinite(value) or not lo<=value<=hi:raise ValueError("number out of range")
    return float(value)

def extract_tags(text):
    fields={}
    rest=text
    for _ in range(2):
        match=TAG.match(rest)
        if not match:break
        tag=match[1].lower()
        if tag in EMOTIONS or tag in EMOTION_ALIASES:
            if "emotion" in fields:break
            fields["emotion"]=emotion(tag)
        elif tag in DELIVERIES or tag in DELIVERY_ALIASES:
            if "delivery" in fields:break
            fields["delivery"]=delivery(tag)
        else:break
        rest=rest[match.end():]
    return rest,fields

def validate(body,*,defaults=False):
    fields={}
    if "emotion" in body and body["emotion"] is not None:
        fields["emotion"]=emotion(body["emotion"],allow_auto=True)
    if "delivery" in body and body["delivery"] is not None:fields["delivery"]=delivery(body["delivery"])
    if "speed" in body and body["speed"] is not None:fields["speed"]=number(body["speed"],.65,1.6)
    if not defaults:
        for k in ("intensity","confidence"):
            if k in body and body[k] is not None:fields[k]=number(body[k],0,1)
    return fields

def effective_speed(base,style,override=None):
    if override is not None:return number(override,.65,1.6)
    return round(min(1.6,max(.65,float(base)*MULTIPLIERS[style])),3)
