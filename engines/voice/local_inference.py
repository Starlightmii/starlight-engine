"""Shared local llama.cpp transport. No cloud fallback or implicit model switch."""
from __future__ import annotations

import json
import time
import urllib.request
import urllib.error
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import re

log = logging.getLogger(__name__)
CONTEXT_FALLBACK = 8192
_SESSION = ContextVar("starlight_local_inference_session", default=None)


class LocalInferenceError(RuntimeError):
    pass


class ContextOverflow(LocalInferenceError):
    pass


@contextmanager
def session(chat_url):
    """Resolve lazily once, keep the same ID and credentials across tool rounds.

    A deterministic legacy tool that doesn't call the LLM makes no discovery
    request. Nesting text/format/tool helpers reuses the enclosing session.
    """
    prior = _SESSION.get()
    if prior is not None and prior["url"] == chat_url:
        yield
        return
    token = _SESSION.set({"url": chat_url, "provider": None})
    try:
        yield
    finally:
        _SESSION.reset(token)


def selected(chat_url):
    from brain import provider
    state = _SESSION.get()
    if state is not None and state["url"] == chat_url and state["provider"] is not None:
        return state["provider"]
    try:
        p = provider.resolve_local(chat_url)
    except (provider.ProviderError, ValueError, OSError) as exc:
        raise LocalInferenceError(str(exc)) from None
    if state is not None and state["url"] == chat_url:
        state["provider"] = p
    from brain import activity
    activity.bind_provider(p)
    return p


def _request(url, payload=None, timeout=8):
    from brain import provider
    p = selected(url)
    if payload is not None:
        if payload.get("model") != p.model:
            raise LocalInferenceError("Model changed before the request was sent")
        payload = dict(payload)
        if not p.llama_cpp and not p.bundled:
            for field in ("chat_template_kwargs", "cache_prompt", "min_p", "repeat_penalty"):
                payload.pop(field, None)
        if p.native_tools is False and payload.get("tools"):
            raise LocalInferenceError("The selected model does not support native tools")
    body = None if payload is None else json.dumps(payload,ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if p.key:
        headers["Authorization"] = "Bearer " + p.key
    req = urllib.request.Request(p.url, data=body, headers=headers)
    import realtime_voice
    realtime_voice._last_local_llm_use = time.time()
    # Shared no-redirect/no-proxy transport and endpoint-bound credentials.
    return provider._OPENER.open(req, timeout=timeout)


def _json(url,payload=None,timeout=8):
    with _request(url,payload,timeout) as r:
        raw = r.read(4*1024*1024+1)
    if len(raw)>4*1024*1024:
        raise LocalInferenceError("Local inference response too large")
    data = json.loads(raw)
    if not isinstance(data,dict) or data.get("error"):
        raise LocalInferenceError("Invalid local inference response")
    from brain.provider import ProviderError
    try:selected(url).verify_response_model(data)
    except ProviderError as exc:raise LocalInferenceError(str(exc)) from None
    return data


def context_size(chat_url):
    return selected(chat_url).context


def count_tokens(chat_url,messages,thinking=False,tools=None):
    p = selected(chat_url)
    n = p.count_input_tokens(messages,tools or [],thinking)
    if n is not None:
        return n
    # Conservative estimate when a compatible server exposes no tokenizer.
    return len(json.dumps(messages,ensure_ascii=False).encode())//2 + len(json.dumps(tools or []).encode())//2 + 64


def prepare(chat_url,messages,max_tokens=300,thinking=False,tools=None):
    with session(chat_url):
        return _prepare(chat_url,messages,max_tokens,thinking,tools)


def _prepare(chat_url,messages,max_tokens,thinking,tools):
    """Keep current user input and system instructions. Trim oldest whole turns."""
    messages=[{"role":m["role"],"content":m["content"]} for m in messages
              if isinstance(m,dict) and m.get("role") in ("system","user","assistant")
              and isinstance(m.get("content"),str)]
    if not messages or messages[-1]["role"]!="user":
        raise LocalInferenceError("Missing current user message")
    ctx=context_size(chat_url)
    max_tokens=max(1,min(int(max_tokens),ctx//4))
    allowed=ctx-max_tokens-64
    def count():
        return count_tokens(chat_url,messages,thinking,tools) if tools else count_tokens(chat_url,messages,thinking)
    n=count()
    original=n
    while n>allowed:
        start=1 if messages[0]["role"]=="system" else 0
        end=start
        while end<len(messages)-1:
            end+=1
            if messages[end-1]["role"]=="assistant":
                break
        if start>=len(messages)-1 or end>=len(messages) or end==start:
            break
        del messages[start:end]
        n=count()
    if n>allowed:
        raise ContextOverflow(f"Current message and system instructions need {n} tokens; available {allowed}. Shorten the message or reduce injected memory.")
    if n<original:
        log.info("[LOCAL_LLM] context trimmed %d -> %d input tokens (ctx %d)",original,n,ctx)
    p=selected(chat_url)
    if tools and p.native_tools is False:
        raise LocalInferenceError("The selected model does not support native tools")
    payload={"model":p.model,"messages":messages,"max_tokens":max_tokens,
            "temperature":0.4 if thinking else 0.7,"top_p":0.9}
    if p.llama_cpp or p.bundled:
        from brain import spark_context
        payload.update(min_p=0.05,repeat_penalty=1.1,cache_prompt=True)
        payload.update(spark_context.template_fields(p,messages,thinking))
    if tools:
        payload["tools"]=tools
    return payload

def final_text(content):
    if not isinstance(content,str):
        return ""
    # MiniCPM5 can emit a second closing tag after the server has already
    # extracted the initial reasoning segment. Only text after the last
    # closing tag is eligible as the final answer.
    parts=re.split(r"</think>",content,flags=re.I)
    if len(parts)>1:
        content=parts[-1]
    if "<think>" in content.lower():
        content=re.split(r"<think>",content,maxsplit=1,flags=re.I)[0]
    return content.strip()

class VisibleText:
    """Suppress inline reasoning tags, including tags split across chunks."""
    def __init__(self):
        self.pending=""
        self.hidden=False
    def feed(self,text,final=False):
        self.pending+=text
        out=[]
        while self.pending:
            target="</think>" if self.hidden else "<think>"
            i=self.pending.lower().find(target)
            if i>=0:
                if not self.hidden:
                    out.append(self.pending[:i])
                self.pending=self.pending[i+len(target):]
                self.hidden=not self.hidden
                continue
            hold=0
            if not final:
                for n in range(1,min(len(target)-1,len(self.pending))+1):
                    if target.startswith(self.pending[-n:].lower()):
                        hold=n
            if not self.hidden:
                out.append(self.pending[:-hold] if hold else self.pending)
            self.pending=self.pending[-hold:] if hold else ""
            break
        return "".join(out)

def answer_quality(content,finish_reason):
    """Reject unfinished or visibly looping completions before TTS."""
    if not isinstance(content,str) or not content.strip():
        return False
    if finish_reason in ("length","content_filter","tool_calls"):
        return False
    if len(re.findall(r"\b(?:wait|let me rephrase|let's check again)\b",content,re.I))>=4:
        return False
    return True

def complete(chat_url,messages,max_tokens=200,thinking=False):
    with session(chat_url):
        return _complete(chat_url,messages,max_tokens,thinking)

def _complete(chat_url,messages,max_tokens,thinking):
    payload=prepare(chat_url,messages,max_tokens,thinking)
    payload["stream"]=False
    for attempt in range(2 if thinking else 1):
        if attempt:
            payload["temperature"]=0.2
            log.warning("[LOCAL_LLM] retrying incomplete/looping reasoning response")
        data=_json(chat_url,payload,timeout=45 if thinking else 25)
        try:
            choice=data["choices"][0]
            content=final_text(choice["message"]["content"])
        except (KeyError,IndexError,TypeError) as e:
            raise LocalInferenceError("Local model returned no completion") from e
        if answer_quality(content,choice.get("finish_reason")):
            return content
    raise LocalInferenceError("Model did not produce a complete final answer")


def iter_content(response,deadline=None,verify=None):
    """Parse OpenAI-compatible SSE; distinguish a clean end from a lost stream."""
    finished=False
    visible=VisibleText()
    for raw in response:
        if deadline is not None and time.monotonic()>deadline:
            raise LocalInferenceError("Local generation deadline exceeded")
        line=raw.decode("utf-8").strip()
        if not line.startswith("data:"):
            continue
        value=line[5:].strip()
        if value=="[DONE]":
            tail=visible.feed("",final=True)
            if tail: yield tail
            return
        try:
            event=json.loads(value)
        except ValueError as exc:
            raise LocalInferenceError("Malformed inference stream") from exc
        if event.get("error"):
            raise LocalInferenceError("Local model reported a generation error")
        if verify:
            from brain.provider import ProviderError
            try:verify(event)
            except ProviderError as exc:raise LocalInferenceError(str(exc)) from None
        for choice in event.get("choices",[]):
            delta=choice.get("delta") or {}
            text=delta.get("content")
            if isinstance(text,str) and text:
                clean=visible.feed(text)
                if clean: yield clean
            if delta.get("tool_calls"):
                raise LocalInferenceError("Unexpected function call in text stream")
            if choice.get("finish_reason") in ("length","content_filter"):
                raise LocalInferenceError("Local generation did not complete")
            if choice.get("finish_reason") is not None:
                finished=True
        if finished:
            tail=visible.feed("",final=True)
            if tail: yield tail
            return
    raise LocalInferenceError("Local inference stream closed without completion")

def stream(chat_url,messages,max_tokens=300,thinking=False):
    with session(chat_url):
        yield from _stream(chat_url,messages,max_tokens,thinking)

def _stream(chat_url,messages,max_tokens,thinking):
    payload=prepare(chat_url,messages,max_tokens,thinking)
    payload["stream"]=True
    # A single retry for a transient failure BEFORE output. Once text has been
    # emitted, never restart the prompt and replay speech.
    emitted=False
    deadline=time.monotonic()+(70 if thinking else 45)
    for attempt in range(2):
        try:
            with _request(chat_url,payload,timeout=25 if thinking else 15) as response:
                session_state=_SESSION.get()
                p=session_state.get("provider") if session_state else None
                for text in iter_content(response,deadline,p.verify_response_model if p else None):
                    emitted=True
                    yield text
            return
        except urllib.error.HTTPError as exc:
            if emitted or attempt or exc.code not in (429,500,502,503,504):
                raise LocalInferenceError(f"Local model HTTP {exc.code}") from exc
        except (OSError,LocalInferenceError) as exc:
            if emitted or attempt:
                raise LocalInferenceError("Local inference interrupted" if emitted else "Local inference failed") from exc
        time.sleep(.25)
