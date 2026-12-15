"""Bounded OpenAI-compatible SSE choice assembly.

Reasoning, candidate prose and tool fragments remain separate. An optional
silent preparation callback sees only a bounded candidate sentence; no tool
is dispatched here. A complete finish marker
AND [DONE] are required before the existing agent can review the choice.
"""
import json
import re
import time

MAX_BYTES=4*1024*1024
MAX_CALLS=20

class StreamProtocolError(ValueError):
    pass

class CandidateSentence:
    """Only a bounded first visible sentence; never a playback authorization."""
    def __init__(self,callback):
        self.callback=callback
        self.pending=""
        self.closed=False

    def feed(self,delta):
        if self.closed or not self.callback:return
        self.pending+=delta
        match=re.search(r"(?<=[.!?。！？])\s+|\n+",self.pending)
        if match:
            text=self.pending[:match.start()].strip()
            self.closed=True
            self.pending=""
            if (16<=len(text)<=96 and not any(c in text for c in '<>`*#{}[]\n\r')
                    and any(c.isalnum() for c in text)):
                try:self.callback(text)
                except Exception:pass
        elif len(self.pending.lstrip())>96 or any(c in self.pending for c in '<>`*#{}[]'):
            self.closed=True
            self.pending=""

    def close(self):
        self.closed=True
        self.pending=""


class ChoiceStream:
    def __init__(self, verify=lambda _:None, *, tools=False, clock=time.monotonic,candidate=None):
        self.verify=verify
        self.tools=tools
        self.clock=clock
        self.started=clock()
        self.last_progress=None
        self.metrics={"events":0}
        self.done=False
        self.finish=None
        self.wire_bytes=0
        self.event=[]
        self.content=[]
        self.reasoning=[]
        self.calls={}
        self.candidate=CandidateSentence(candidate)

    def _mark(self,key):
        self.last_progress=self.clock()
        self.metrics.setdefault(key,round((self.last_progress-self.started)*1000,1))

    def feed(self,raw):
        if self.done:raise StreamProtocolError("Data after stream completion")
        self.wire_bytes+=len(raw)
        if self.wire_bytes>MAX_BYTES:raise StreamProtocolError("Provider stream too large")
        try:line=raw.decode("utf-8").rstrip("\r\n")
        except UnicodeError:raise StreamProtocolError("Invalid stream encoding") from None
        if not line:
            if self.event:
                payload="\n".join(self.event)
                self.event.clear()
                self._event(payload)
            return
        if line.startswith("data:"):
            self.event.append(line[5:].lstrip(" "))

    def _event(self,payload):
        if payload=="[DONE]":
            if self.finish is None:raise StreamProtocolError("Missing finish reason")
            self.done=True
            return
        try:obj=json.loads(payload)
        except ValueError:raise StreamProtocolError("Malformed provider event") from None
        if not isinstance(obj,dict) or obj.get("error"):
            raise StreamProtocolError("Provider reported a stream error")
        self.verify(obj)
        choices=obj.get("choices")
        if not isinstance(choices,list) or len(choices)>1:
            raise StreamProtocolError("Invalid streamed choices")
        self.metrics["events"]+=1
        if not choices:return  # optional usage event
        c=choices[0]
        if not isinstance(c,dict) or c.get("index",0)!=0 or self.finish is not None:
            raise StreamProtocolError("Unexpected streamed choice")
        d=c.get("delta")
        if not isinstance(d,dict):raise StreamProtocolError("Invalid streamed delta")
        if d.get("role") not in (None,"assistant") or d.get("function_call"):
            raise StreamProtocolError("Unexpected streamed role or legacy call")
        for key,parts,metric in (("content",self.content,"first_content_delta_ms"),
                                 ("reasoning_content",self.reasoning,"first_reasoning_delta_ms")):
            value=d.get(key)
            if value is not None:
                if not isinstance(value,str):raise StreamProtocolError("Invalid streamed text")
                if value:
                    self._mark(metric)
                    parts.append(value)
        fragments=d.get("tool_calls")
        if fragments is not None:
            if not self.tools or not isinstance(fragments,list) or len(fragments)>MAX_CALLS:
                raise StreamProtocolError("Unexpected streamed tool calls")
            for part in fragments:
                if not isinstance(part,dict) or type(part.get("index")) is not int or not 0<=part["index"]<MAX_CALLS:
                    raise StreamProtocolError("Invalid streamed tool index")
                if part.get("type") not in (None,"function"):
                    raise StreamProtocolError("Invalid streamed tool type")
                call=self.calls.setdefault(part["index"],{"id":"","type":"function","function":{"name":"","arguments":""}})
                ident=part.get("id")
                if ident is not None:
                    if not isinstance(ident,str) or len(call["id"])+len(ident)>200:
                        raise StreamProtocolError("Invalid streamed tool identity")
                    call["id"]+=ident
                if ident:self._mark("first_tool_delta_ms")
                f=part.get("function")
                if f is not None:
                    if not isinstance(f,dict):raise StreamProtocolError("Invalid streamed function")
                    for key in ("name","arguments"):
                        value=f.get(key)
                        if value is not None:
                            if not isinstance(value,str):
                                raise StreamProtocolError("Invalid streamed tool fragment")
                            if value:self._mark("first_tool_delta_ms")
                            call["function"][key]+=value
                            if key=="name" and len(call["function"][key])>128:
                                raise StreamProtocolError("Streamed function name too large")
        finish=c.get("finish_reason")
        if self.calls or finish is not None:
            self.candidate.close()
        elif isinstance(d.get("content"),str):
            self.candidate.feed(d["content"])
        if finish is not None:
            if finish not in ("stop","tool_calls","length","content_filter"):
                raise StreamProtocolError("Unknown stream finish reason")
            self.finish=finish

    def result(self):
        if not self.done or self.finish is None:
            raise StreamProtocolError("Provider stream closed without completion")
        msg={"role":"assistant","content":"".join(self.content)}
        if self.reasoning:msg["reasoning_content"]="".join(self.reasoning)
        if self.calls:
            if self.finish!="tool_calls" or sorted(self.calls)!=list(range(len(self.calls))):
                raise StreamProtocolError("Incomplete streamed tool batch")
            calls=[self.calls[i] for i in range(len(self.calls))]
            seen=set()
            for c in calls:
                if not c["id"] or c["id"] in seen or not c["function"]["name"]:
                    raise StreamProtocolError("Incomplete streamed tool identity")
                seen.add(c["id"])
                try:args=json.loads(c["function"]["arguments"])
                except ValueError:raise StreamProtocolError("Incomplete streamed tool arguments") from None
                if not isinstance(args,dict):
                    raise StreamProtocolError("Invalid streamed tool arguments")
            msg["tool_calls"]=calls
        elif self.finish=="tool_calls":
            raise StreamProtocolError("Missing streamed tool calls")
        return {"message":msg,"finish_reason":self.finish,
                "stream_metrics":{**self.metrics,"total_ms":round((self.clock()-self.started)*1000,1)}}
