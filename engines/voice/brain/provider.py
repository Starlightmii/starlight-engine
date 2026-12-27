"""OpenAI-compatible providers, with endpoint-bound credentials.

The selected provider is frozen for a turn. Secrets never enter model
messages, tool results or telemetry. No HTTP redirects or implicit proxy.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from contextlib import contextmanager
from contextvars import ContextVar
import asyncio
import argparse
import getpass
import ipaddress
import json
import os
from pathlib import Path
import sys
import time
import tempfile
import urllib.error
import urllib.request
from . import model_discovery as discovery, inference_priority, provider_health, spark_context
from .stream_protocol import ChoiceStream, StreamProtocolError
from urllib.parse import urlsplit,urlunsplit

DEFAULT_LOCAL="http://127.0.0.1:8081/v1"
DEFAULT_MODEL="moonlight-minicpm5-2b"

class ProviderError(RuntimeError):pass
class ProviderCancelled(ProviderError):pass

_CALL_OBSERVATION=ContextVar("starlight_provider_observation",default=None)
_CANCEL_CHECK=ContextVar("starlight_provider_cancel",default=None)
_CANCEL_POLL=ContextVar("starlight_provider_cancel_poll",default=.15)

def _decode_choice(raw, verify, *, tools):
    """Decode exactly one complete batch response before any tool dispatch."""
    if len(raw)>4*1024*1024:
        raise ProviderError("Provider response too large")
    try:
        value=json.loads(raw)
    except (ValueError, RecursionError):
        raise ProviderError("Malformed provider response") from None
    if not isinstance(value,dict) or value.get("error"):
        raise ProviderError("Provider returned an error")
    verify(value)
    choices=value.get("choices")
    if not isinstance(choices,list) or len(choices)!=1 or not isinstance(choices[0],dict):
        raise ProviderError("Invalid provider choices")
    choice=choices[0]
    message=choice.get("message")
    if (not isinstance(message,dict) or message.get("role") not in (None,"assistant")
            or message.get("function_call") or choice.get("index",0)!=0
            or choice.get("finish_reason") not in ("stop","tool_calls","length","content_filter")
            or message.get("content") is not None and not isinstance(message["content"],str)
            or message.get("tool_calls") and (not tools or not isinstance(message["tool_calls"],list))):
        raise ProviderError("Incomplete or invalid provider choice")
    return {"message":message,"finish_reason":choice["finish_reason"]}

async def _bounded_response(response):
    data=bytearray()
    async for chunk in response.content.iter_chunked(65536):
        data.extend(chunk)
        if len(data)>4*1024*1024:raise ProviderError("Provider response too large")
    return bytes(data)

@contextmanager
def interruptible(check,*,poll_interval=None):
    """Scope cancellation checks and optional faster polling to one request."""
    if poll_interval is not None and (type(poll_interval) not in (int,float)
                                      or not .02<=poll_interval<=.15):
        raise ValueError("Cancellation poll interval must be 20-150 ms")
    token=_CANCEL_CHECK.set(check)
    poll_token=_CANCEL_POLL.set(poll_interval) if poll_interval is not None else None
    try:yield
    finally:
        if poll_token is not None:_CANCEL_POLL.reset(poll_token)
        _CANCEL_CHECK.reset(token)

async def _post_cancellable(url,headers,body,timeout,check):
    import aiohttp
    if check():raise ProviderCancelled("Generation cancelled before request")
    async def receive():
        async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=timeout),trust_env=False) as session:
            async with session.post(url,data=body,headers=headers,allow_redirects=False) as response:
                if response.status!=200:raise ProviderError(f"Provider HTTP {response.status}")
                return await _bounded_response(response)
    pending=asyncio.create_task(receive())
    try:
        while True:
            done,_=await asyncio.wait({pending},timeout=_CANCEL_POLL.get())
            if check():raise ProviderCancelled("Generation cancelled")
            if done:return pending.result()
    except aiohttp.ClientError as exc:
        raise ProviderError(f"Provider request failed ({type(exc).__name__})") from None
    finally:
        if not pending.done():
            pending.cancel()
            try:await pending
            except (asyncio.CancelledError,aiohttp.ClientError,ProviderError):pass
        elif pending.cancelled():pass
        else:
            # Retrieve a completed exception even if cancellation won the race.
            pending.exception()

async def _post_stream(req, timeout, check, verify, *, tools,candidate=None, first_timeout=None,output_timeout=None,on_content=None):
    """Cancellable SSE transport; never release a partially received call."""
    import aiohttp
    if check():raise ProviderCancelled("Generation cancelled before request")
    collector=ChoiceStream(verify,tools=tools,candidate=candidate)
    started=time.monotonic()
    metrics=_CALL_OBSERVATION.get()
    if metrics is None:metrics={}
    idle_timeout=provider_health.seconds("CLOUD_IDLE",15) if first_timeout is not None else None
    async def receive():
        async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=timeout),trust_env=False) as session:
            async with session.post(req.full_url,data=req.data,
                    headers=dict(req.header_items()),allow_redirects=False) as response:
                if response.status!=200:raise ProviderError(f"Provider HTTP {response.status}")
                if response.content_type=="application/json" and first_timeout is not None:
                    # Some compatible cloud gateways accept stream=true but
                    # reply with a complete batch. Never re-request it.
                    result=_decode_choice(await _bounded_response(response),verify,tools=tools)
                    observed=_CALL_OBSERVATION.get()
                    if observed is not None:
                        observed.update(transport="batch",stream_ignored=True)
                    return result
                if response.content_type!="text/event-stream":
                    raise ProviderError("Provider did not return an event stream")
                async for line in response.content:
                    if _CANCEL_POLL.get()<.15 and check():
                        raise ProviderCancelled("Generation cancelled")
                    before=len(collector.content)
                    collector.feed(line)
                    # No raw text escapes a tool-capable call. Speak only a
                    # validated visible delta, never reasoning or a bad finish.
                    if (on_content is not None and len(collector.content)>before
                            and collector.finish in (None,"stop")):
                        on_content(collector.content[-1])
                    if collector.done:
                        return collector.result()
                return collector.result()  # raises if the stream was truncated
    pending=asyncio.create_task(receive())
    try:
        while True:
            done,_=await asyncio.wait({pending},timeout=_CANCEL_POLL.get())
            if check():raise ProviderCancelled("Generation cancelled")
            if done:return pending.result()
            # Keepalives, role headers and empty deltas cannot buy an extension.
            now=time.monotonic()
            if first_timeout is not None and collector.last_progress is None and now-started >= first_timeout:
                metrics["deadline_phase"]="first_delta"
                raise ProviderError("Provider stream first token timeout")
            if (output_timeout is not None and now-started>=output_timeout and
                    "first_content_delta_ms" not in collector.metrics and
                    "first_tool_delta_ms" not in collector.metrics):
                metrics["deadline_phase"]="output"
                raise ProviderError("Provider stream answer or tool timeout")
            if idle_timeout is not None and collector.last_progress is not None and now-collector.last_progress>=idle_timeout:
                metrics["deadline_phase"]="idle"
                raise ProviderError("Provider stream idle timeout")
    except TimeoutError:
        metrics["deadline_phase"]="total"
        raise ProviderError("Provider stream total timeout") from None
    except StreamProtocolError as exc:
        raise ProviderError(str(exc)) from None
    except (aiohttp.ClientError,ValueError) as exc:
        raise ProviderError(f"Provider stream failed ({type(exc).__name__})") from None
    finally:
        if metrics.get("transport")=="stream":
            metrics.update(stream_events=collector.metrics["events"],response_bytes=collector.wire_bytes)
            if collector.last_progress is not None:
                metrics["last_delta_ms"]=round((collector.last_progress-collector.started)*1000,1)
                metrics["first_delta_ms"]=min(v for k,v in collector.metrics.items() if k.startswith("first_"))
                for key in ("first_tool_delta_ms","first_content_delta_ms","first_reasoning_delta_ms"):
                    if key in collector.metrics:metrics[key]=collector.metrics[key]
        if not pending.done():
            pending.cancel()
            try:await pending
            except (asyncio.CancelledError,aiohttp.ClientError,ProviderError,StreamProtocolError,TimeoutError,ValueError):pass
        elif not pending.cancelled():
            pending.exception()


def _request_bytes(req,timeout):
    check=_CANCEL_CHECK.get()
    if check is not None:
        # The voice runtime uses synchronous worker threads, not a nested
        # event loop. Closing this task closes its HTTP connection.
        try:asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(_post_cancellable(req.full_url,dict(req.header_items()),req.data,timeout,check))
        raise ProviderError("Interruptible inference requires a synchronous worker")
    with _OPENER.open(req,timeout=timeout) as r:
        return r.read(4*1024*1024+1)

def base_url(value):
    u=urlsplit(str(value).strip())
    if u.scheme not in ("http","https") or not u.hostname or u.username or u.password or u.query or u.fragment:
        raise ValueError("Use an HTTP(S) API base URL without credentials, query or fragment")
    try:loopback=ipaddress.ip_address(u.hostname).is_loopback
    except ValueError:loopback=u.hostname.casefold()=="localhost"
    if u.scheme=="http" and not loopback:
        raise ValueError("Non-loopback providers must use HTTPS")
    if u.port is not None and not 1<=u.port<=65535:raise ValueError("Invalid port")
    path=u.path.rstrip("/")
    for suffix in ("/chat/completions","/models"):
        if path.endswith(suffix):
            path=path[:-len(suffix)].rstrip("/")
            break
    if not path:path="/v1"
    return urlunsplit((u.scheme,u.netloc,path,"",""))

def _key_path():
    x=os.getenv("XDG_CONFIG_HOME","")
    root=Path(x) if x and Path(x).is_absolute() else Path.home()/".config"
    return root/"starlight"/"provider-keys.json"

def _keys():
    p=_key_path()
    if not p.exists():return {}
    if p.is_symlink() or p.stat().st_uid!=os.getuid() or p.stat().st_mode&0o077:
        raise ProviderError("Provider key file must be owner-only (0600)")
    try:
        data=json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data,dict):raise ValueError()
        return data
    except (OSError,ValueError):raise ProviderError("Invalid provider key file") from None

def _save_key(base,key):
    p=_key_path();p.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    if p.parent.is_symlink() or p.parent.stat().st_uid!=os.getuid():raise ProviderError("Unsafe provider config directory")
    data=_keys()
    if key:data[base]=key
    else:data.pop(base,None)
    fd,tmp=tempfile.mkstemp(prefix=".keys-",dir=p.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:
            json.dump(data,f);f.flush();os.fsync(f.fileno())
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**k):
        raise ProviderError("Provider redirects are disabled")

_OPENER=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())

def _credential(base):
    key=_keys().get(base,"")
    if not isinstance(key,str) or len(key)>4096 or any(c in key for c in "\r\n"):
        raise ProviderError("Invalid provider credential")
    return key

def _fetch_json(url,key,payload=None,timeout=2.0):
    headers={"Accept":"application/json"}
    if key:headers["Authorization"]="Bearer "+key
    data=None
    if payload is not None:
        headers["Content-Type"]="application/json"
        data=json.dumps(payload,ensure_ascii=False).encode()
    req=urllib.request.Request(url,data=data,headers=headers)
    try:
        with _OPENER.open(req,timeout=timeout) as r:
            raw=r.read(2*1024*1024+1)
        if len(raw)>2*1024*1024:raise ValueError("response too large")
        value=json.loads(raw)
        if not isinstance(value,dict) or value.get("error"):raise ValueError("invalid response")
        return value
    except urllib.error.HTTPError as exc:
        raise ProviderError(f"Local API HTTP {exc.code}") from None
    except (OSError,ValueError,TypeError) as exc:
        raise ProviderError(f"Local API unavailable ({type(exc).__name__})") from None

def local_status(cfg=None):
    if cfg is None:
        from llm_endpoints import get_llm_config
        cfg=get_llm_config()
    try:
        base=base_url(cfg["local_url"])
        key=_credential(base)
        preferred=cfg.get("local_model","auto")
        result=discovery.status(base,preferred,key,lambda url:_fetch_json(url,key))
        return {**result,"base_url":base,"selection":preferred,"key_configured":bool(key)}
    except (ValueError,ProviderError,KeyError,OSError):
        return {"state":"unavailable","error":"Invalid local provider configuration","model":None,"models":[]}

@dataclass(frozen=True)
class Provider:
    name:str
    base:str
    model:str
    key:str=field(repr=False,default="")
    context:int=8192
    bundled:bool=False
    llama_cpp:bool=False
    native_tools:bool|None=None
    display_model:str|None=None
    context_verified:bool=False
    @property
    def url(self):return self.base+"/chat/completions"
    def verify_response_model(self,value):
        # A llama.cpp server can be reloaded between tool rounds. Reject an
        # explicitly different response ID rather than execute its tool calls
        # as though they came from the frozen provider. Some APIs omit model.
        actual=value.get("model")
        usage=value.get("usage")
        observed=_CALL_OBSERVATION.get()
        if isinstance(usage,dict) and observed is not None:
            for field in ("prompt_tokens","completion_tokens"):
                if type(usage.get(field)) is int and 0<=usage[field]<10**8:
                    observed[field]=usage[field]
            details=usage.get("completion_tokens_details")
            if (isinstance(details,dict) and type(details.get("reasoning_tokens")) is int
                    and 0<=details["reasoning_tokens"]<10**8):
                observed["reasoning_tokens"]=details["reasoning_tokens"]
        if (self.name=="cloud" and isinstance(actual,str) and
                actual.strip().lower() in ("keepalive","heartbeat","unknown")):
            # Transport placeholders are not upstream model identities.
            return
        observation = _CALL_OBSERVATION.get()
        if (observation is not None and isinstance(actual, str) and actual.strip()
                and len(actual) <= 200 and not any(ord(c) < 32 or ord(c) == 127 for c in actual)
                and not (self.key and self.key in actual)):
            observation["reported_model"] = actual
        if (self.name=="local" and self.llama_cpp and isinstance(actual,str)
                and actual and actual!=self.model):
            raise ProviderError("Local server changed models during the turn; no new action was accepted")

    def count_input_tokens(self,messages,schemas,reasoning):
        if not (self.llama_cpp or self.bundled):
            return None
        payload={"model":self.model,"messages":messages,
                 **spark_context.template_fields(self,messages,reasoning)}
        if schemas:payload["tools"]=schemas
        try:
            result=_fetch_json(self.url+"/input_tokens",self.key,payload,timeout=4)
            n=result.get("input_tokens")
            if type(n) is int and n>0:return n
        except ProviderError as exc:
            if str(exc) not in ("Local API HTTP 404","Local API HTTP 405"):raise
        root=discovery.server_root(self.base)
        try:
            prompt=_fetch_json(root+"/apply-template",self.key,payload,timeout=4).get("prompt")
            if not isinstance(prompt,str):return None
            tokens=_fetch_json(root+"/tokenize",self.key,{"content":prompt,"add_special":False},timeout=4).get("tokens")
            return len(tokens) if isinstance(tokens,list) and tokens else None
        except ProviderError as exc:
            if str(exc) in ("Local API HTTP 404","Local API HTTP 405"):return None
            raise

    def _chat_request(self,messages,schemas,reasoning,max_tokens,*,require_tool=False,preferred_tool=None,response_schema=None,stream=False):
        payload={"model":self.model,"messages":messages,"stream":stream,
                 "max_tokens":max_tokens,"tools":schemas,"tool_choice":"required" if require_tool else "auto"} if schemas else {
                     "model":self.model,"messages":messages,"stream":stream,"max_tokens":max_tokens}
        if response_schema is not None and not schemas and (self.bundled or self.llama_cpp):
            payload["response_format"]={"type":"json_object","schema":response_schema}
        if preferred_tool and schemas:
            payload["tool_choice"] = {"type": "function", "function": {"name": preferred_tool}}
        # Native template arguments are llama.cpp-specific. Do not send
        # these to an unrelated OpenAI-compatible server.
        if self.bundled or self.llama_cpp:
            payload.update(temperature=.2 if reasoning else .7,top_p=.9,min_p=.05,
                           repeat_penalty=1.1,cache_prompt=True,
                           **spark_context.template_fields(self,messages,reasoning))
        if (self.name=="local" and (self.bundled or self.llama_cpp)
                and "lfm3" in self.model.casefold() and (schemas or response_schema is not None)):
            payload.update(temperature=.1,top_k=50,top_p=1.,min_p=0.,repeat_penalty=1.1)
        # Generic chat gateways differ in effort support. Do not send a
        # vendor-specific template. Only apply a selected compatible profile.
        if self.name=="cloud":
            effort=os.getenv("STARLIGHT_CLOUD_REASONING_EFFORT","").strip().lower()
            if effort in ("low","medium","high"):
                payload["reasoning_effort"]=effort if reasoning else "none"
        observation=_CALL_OBSERVATION.get()
        if observation is not None:
            if "reasoning_effort" in payload:observation["reasoning_effort"]=payload["reasoning_effort"]
            observation["transport"]="stream" if stream else "batch"
            observation["tool_count"]=len(schemas or ())
            observation["request_max_tokens"]=max_tokens
        if self.name=="local":
            import time
            import realtime_voice
            realtime_voice._last_local_llm_use=time.time()
        headers={"Content-Type":"application/json","Accept":"text/event-stream" if stream else "application/json"}
        if self.key:headers["Authorization"]="Bearer "+self.key
        data=json.dumps(payload,ensure_ascii=False,separators=(",",":")).encode()
        if observation is not None:observation["request_bytes"]=len(data)
        return urllib.request.Request(self.url,data=data,headers=headers)

    def _run_observed(self, operation, *args, **kwargs):
        started = time.monotonic()
        # A per-call mutable observation also follows asyncio's copied context.
        # It never changes the response/choice contract or the frozen selection.
        observation = {}
        token = _CALL_OBSERVATION.set(observation)
        def note(ok, error=None):
            try:
                from .provider_settings import record_use
                elapsed=(time.monotonic()-started)*1000
                provider_health.record(self,error,elapsed,batch_only=bool(observation.get("stream_ignored")),
                                       incomplete=observation.get("finish_reason")=="length")
                record_use(self, ok, error, elapsed, reported_model=observation.get("reported_model"),
                           metrics=observation)
            except Exception:
                pass  # Telemetry must never change the inference outcome.
        try:
            try:
                with inference_priority.provider_admission(self.name):
                    result = operation(*args, **kwargs)
            except inference_priority.PriorityBusy as exc:
                error = ProviderError(str(exc))
                note(False, error)
                raise error from None
            except Exception as exc:
                note(False, exc)
                raise
            if isinstance(result,dict):
                if kwargs.get("on_content") is not None and "prompt_tokens" in observation:
                    result["prompt_tokens"]=observation["prompt_tokens"]
                stream=result.get("stream_metrics") or {}
                timings=[stream[k] for k in ("first_content_delta_ms","first_tool_delta_ms","first_reasoning_delta_ms")
                         if isinstance(stream.get(k),(int,float))]
                if timings:observation["first_delta_ms"]=min(timings)
                finish=result.get("finish_reason")
                if finish in ("stop","tool_calls","length","content_filter"):
                    observation["finish_reason"]=finish
                # Transport completion is not a usable inference outcome.
                # Retain the choice for the agent's existing recovery policy.
                if finish=="content_filter":
                    note(False,ProviderError("Provider response content filtered"))
                    return result
                message=result.get("message") or {}
                content=message.get("content")
                has_text=isinstance(content,str) and bool(content.strip())
                if finish=="length" or (finish=="stop" and not has_text and not message.get("tool_calls")) or (finish=="tool_calls" and not message.get("tool_calls")):
                    if finish=="length":
                        completion=observation.get("completion_tokens")
                        reasoning_tokens=observation.get("reasoning_tokens")
                        observation["reasoning_budget_exhausted"]=(
                            type(completion) is int and type(reasoning_tokens) is int
                            and completion>0 and reasoning_tokens>=completion-1)
                        error=ProviderError("Provider response exhausted the output budget")
                    else:
                        error=ProviderError("Provider response contained no usable answer or tool call")
                    note(False,error)
                    return result
            note(True)
            return result
        finally:
            _CALL_OBSERVATION.reset(token)

    def request_stream(self,messages,schemas,reasoning=True,max_tokens=768,timeout=35,*,require_tool=False,preferred_tool=None,candidate=None,response_schema=None,first_timeout=None,output_timeout=None,on_content=None):
        if on_content is not None and (schemas or candidate or response_schema is not None):
            raise ProviderError("Visible streaming requires a conversation without tools or a schema")
        return self._run_observed(self._request_stream,messages,schemas,reasoning,max_tokens,timeout,
            require_tool=require_tool,preferred_tool=preferred_tool,candidate=candidate,response_schema=response_schema,first_timeout=first_timeout,output_timeout=output_timeout,on_content=on_content)

    def _request_stream(self,messages,schemas,reasoning,max_tokens,timeout,*,require_tool,preferred_tool,candidate,response_schema=None,first_timeout=None,output_timeout=None,on_content=None):
        if response_schema is not None and (schemas or candidate is not None or not (self.bundled or self.llama_cpp)):
            raise ProviderError("Structured streaming requires local schema support without tools or speech preparation")
        req=self._chat_request(messages,schemas,reasoning,max_tokens,require_tool=require_tool,
                               preferred_tool=preferred_tool,stream=True,response_schema=response_schema)
        check=_CANCEL_CHECK.get() or (lambda:False)
        try:asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(_post_stream(req,timeout,check,self.verify_response_model,tools=bool(schemas),candidate=candidate,first_timeout=first_timeout,output_timeout=output_timeout,on_content=on_content))
        raise ProviderError("Streaming inference requires a synchronous worker")

    def request(self,messages,schemas,reasoning=True,max_tokens=768,timeout=35,*,require_tool=False,preferred_tool=None,response_schema=None):
        return self._run_observed(self._request,messages,schemas,reasoning,max_tokens,timeout,
            require_tool=require_tool,preferred_tool=preferred_tool,response_schema=response_schema)

    def _request(self,messages,schemas,reasoning,max_tokens,timeout,*,require_tool,preferred_tool,response_schema):
        req=self._chat_request(messages,schemas,reasoning,max_tokens,require_tool=require_tool,
                               preferred_tool=preferred_tool,response_schema=response_schema)
        try:
            raw=_request_bytes(req,timeout)
            return _decode_choice(raw,self.verify_response_model,tools=bool(schemas))
        except urllib.error.HTTPError as e:raise ProviderError(f"Provider HTTP {e.code}") from None
        except (OSError,ValueError,KeyError,IndexError,TypeError) as e:
            raise ProviderError(f"Provider request failed ({type(e).__name__})") from None

def configured(mode, *, cfg=None, key=None):
    from llm_endpoints import get_llm_config
    cfg=get_llm_config() if cfg is None else cfg
    local=mode=="local"
    base=base_url(cfg["local_url" if local else "router_url"])
    key=_credential(base) if key is None else key
    if not local:
        model=str(cfg["cloud_model"]).strip()
        if not model or len(model)>200:raise ProviderError("Model name is required")
        return Provider("cloud",base,model,key,32768)
    return resolve_local(base,cfg=cfg,key=key)

def resolve_local(url=None,*,cfg=None,key=None):
    """Freeze one local endpoint and its actual model for a whole turn."""
    if cfg is None:
        from llm_endpoints import get_llm_config
        cfg=get_llm_config()
    configured_base=base_url(cfg["local_url"])
    base=base_url(url) if url is not None else configured_base
    if key is None:key=_credential(base)
    preferred=cfg.get("local_model","auto") if base==configured_base else "auto"
    # Never launch an unrelated bundled server or guess a stale alias.
    try:
        info=discovery.fresh(base,preferred,key,lambda url:_fetch_json(url,key))
    except discovery.DiscoveryError as exc:
        raise ProviderError(str(exc)) from None
    bundled=(base==DEFAULT_LOCAL and info.model==DEFAULT_MODEL and info.llama_cpp and info.native_tools is not False
             and (not info.model_file or "minicpm" in info.model_file.lower()))
    return Provider("local",base,info.model,key,info.context or 8192,bundled,
                    info.llama_cpp,info.native_tools,info.display_model,info.context is not None)

def _execution_status():
    """Describe the live runtime target independently of the inference host."""
    from desktop import access
    from . import universal
    policy = access.status()
    modern = universal.enabled()
    selected = policy["mode"]
    # Historical desktop grants do not silently become full host authority.
    host = modern and selected in ("ask", "system")
    return {"workspace": "host" if host else "isolated",
            "agent_mode": "universal" if modern else "legacy",
            "execution_access": selected,
            "approval_required": not (modern and selected == "system")}


def status(*, cfg=None, mode=None):
    """Describe the configured next-turn route from one caller-owned snapshot."""
    from llm_endpoints import get_llm_config
    from realtime_voice import get_mode
    cfg=get_llm_config() if cfg is None else cfg
    mode=get_mode() if mode is None else mode
    local=mode=="local"
    detected=local_status(cfg)
    execution = _execution_status()
    if local:
        return {**execution,"mode":mode,"provider":"local","model":detected.get("model"),
                "display_model":detected.get("display_model"),
                "key_configured":detected.get("key_configured",False),
                "native_tools":detected.get("native_tools"),
                "valid":detected.get("state")=="ready","state":detected.get("state"),
                "context":detected.get("context"),"local":detected}
    try:
        base=base_url(cfg["router_url"])
        key=bool(_credential(base))
        from .provider_settings import view
        cloud = view("cloud", cfg)
        return {**execution,"mode":mode,"provider":"cloud","model":str(cfg["cloud_model"]),
                "display_model":str(cfg["cloud_model"]),"base_url":base,
                "key_configured":key,"native_tools":cloud.get("native_tools"),
                "valid":cloud.get("configured",False),"state":cloud["state"],
                "reachable":cloud.get("reachable"),"last_test":cloud.get("last_test"),
                "local":detected}
    except (ValueError,ProviderError,KeyError,OSError):
        return {**execution,"mode":mode,"provider":"cloud","model":"configuration error","valid":False,"local":detected}

def cli(argv=None):
    p=argparse.ArgumentParser(prog="starlight provider")
    sub=p.add_subparsers(dest="action",required=True)
    sub.add_parser("status")
    configure=sub.add_parser("configure",help="Set API base, model and a private key")
    configure.add_argument("provider",choices=["local","cloud"])
    check=sub.add_parser("test",help="Check the configured provider with a harmless native tool")
    check.add_argument("provider",choices=["local","cloud"])
    key=sub.add_parser("key",help="Store or clear the key for the configured endpoint")
    key.add_argument("provider",choices=["local","cloud"])
    args=p.parse_args(argv)
    try:
        if args.action=="status":
            # A short-lived CLI cannot wait for a lazy UI polling thread.
            # Prefer the live engine's registry (including F5 overrides).
            try:
                live=_fetch_json("http://127.0.0.1:8760/activity","",timeout=2)
                info=live.get("provider")
                if isinstance(info,dict) and info.get("local",{}).get("state")!="detecting":
                    print(json.dumps(info,indent=2));return 0
            except ProviderError:
                pass
            try:resolve_local()
            except (ProviderError,ValueError,OSError):pass
            print(json.dumps(status(),indent=2));return 0
        if args.action=="test":
            selected=configured("local" if args.provider=="local" else "omni")
            schema={"type":"function","function":{"name":"test_echo","description":"Return the test word","parameters":{"type":"object","properties":{"word":{"type":"string"}},"required":["word"]}}}
            c=selected.request([{"role":"user","content":"Call test_echo with word ready."}],[schema],False,128)
            calls=c["message"].get("tool_calls") or []
            ok=any(x.get("function",{}).get("name")=="test_echo" for x in calls)
            print("Provider reachable; native test call "+("received." if ok else "not returned."))
            return 0 if ok else 1
        if not sys.stdin.isatty():raise ProviderError("Use an interactive terminal to configure API credentials")
        from llm_endpoints import get_llm_config,set_llm_config
        cfg=get_llm_config()
        local=args.provider=="local"
        field="local_url" if local else "router_url"
        model_field="local_model" if local else "cloud_model"
        base=base_url(cfg[field])
        if args.action=="configure":
            base=base_url(input(f"API base [{base}]: ").strip() or base)
            default_model="auto" if local and base!=base_url(cfg[field]) else cfg[model_field]
            model=input(f"Model ({'auto-detect or exact ID' if local else 'exact ID'}) [{default_model}]: ").strip() or default_model
            if not model or len(model)>200 or any(ord(c)<32 for c in model):raise ProviderError("Invalid model identifier")
            # Prefer the live registry. Only fall back to file configuration
            # if the local engine is unavailable, not when it rejects values.
            updates={"llm_"+field:base,"llm_"+model_field:model}
            request=urllib.request.Request("http://127.0.0.1:8760/config",data=json.dumps(updates).encode(),headers={"Content-Type":"application/json"})
            try:
                with _OPENER.open(request,timeout=4) as r:ack=json.load(r)
                if (ack.get("changed") or {}).get("llm_error"):raise ProviderError("Engine rejected provider configuration")
                actual=(ack.get("changed") or {}).get("llm") or {}
                if actual.get(field)!=base or actual.get(model_field)!=model:raise ProviderError("Engine did not confirm provider configuration")
            except urllib.error.URLError as e:
                if isinstance(e,urllib.error.HTTPError):raise ProviderError("Engine rejected configuration") from None
                set_llm_config(**{field:base,model_field:model})
        print("Credential will be used only for:",base)
        secret=getpass.getpass("API key (blank to clear): ")
        if len(secret)>4096 or any(c in secret for c in "\r\n"):raise ProviderError("Invalid credential")
        _save_key(base,secret)
        print("Credential stored." if secret else "Credential cleared.")
        print("Select this provider in F5 or first-run setup. Test it with starlight provider test "+args.provider+".")
        return 0
    except (ValueError,ProviderError,OSError) as e:
        print("Provider:",str(e),file=sys.stderr);return 2
