"""Task-specific output contracts. Keep JSON valid and translations clean.

The model generates the content; this layer validates structure and removes
only an exact echoed source-text label for translation-only requests.
"""
from __future__ import annotations
import json
import re
import local_inference as L

def kind(text):
    q=text.strip()
    if re.search(r"\b(?:answer|return|output|respond)\s+(?:with\s+)?(?:only|just)\s+(?:with\s+)?(?:the\s+)?(?:next\s+)?(?:number|decimal|fraction)\b|\banswer only as a fraction\b",q,re.I):
        return "numeric"
    if re.search(r"\b(?:return|output|produce|respond (?:with|in)|give(?: me)?|generate|create)\b.{0,65}\bjson\b",q,re.I|re.S) and not re.match(r"^(?:explain|what|why|how)\b",q,re.I):
        return "json"
    if re.match(r"^(?:please\s+)?translate\b",q,re.I) and re.search(r"\b(?:only (?:the )?translation|translation only|no (?:other text|explanation|commentary))\b",q,re.I):
        return "translation"
    return None

def translation_parts(text):
    q=re.sub(r"\s*[.!?]?\s*(?:return|output|give(?: me)?)\s+only\s+(?:the\s+)?translation[.!? ]*$","",text.strip(),flags=re.I)
    q=re.sub(r"\s*[.!?]?\s*translation only[.!? ]*$","",q,flags=re.I)
    m=re.fullmatch(r"(?:please\s+)?translate\s+(.+?)\s+(?:into|to)\s+([A-Za-z][A-Za-z -]{1,35})[.!? ]*",q,re.I|re.S)
    if m:return m.group(1).strip(" \"'"),m.group(2).strip()
    return None,None

def clean_translation(answer,source):
    a=answer.strip()
    if source:
        # A label such as "source -> translated text" is not the requested
        # translation-only format. Only strip the exact source and separator.
        a=re.sub(r"^\s*[\"']?"+re.escape(source)+r"[\"']?\s*(?:→|->|=>|:|=)\s*","",a,flags=re.I)
    return a.strip()

def _same_text(a,b):
    return re.sub(r"[^\w]","",a.casefold())==re.sub(r"[^\w]","",b.casefold())

def literal_object_schema(text):
    """Derive a closed schema from a user's explicit single-key specification.

    The allowed key/value are supplied by the user, not a benchmark lookup.
    Leave open-ended JSON requests to the model's general JSON mode.
    """
    match=re.fullmatch(r"(?:please\s+)?(?:return|output|produce|generate|create|give me)\s+(?:a\s+)?JSON\s+object\s+with\s+(?:the\s+)?key\s+([A-Za-z_][\w-]*)\s+and\s+(?:the\s+)?value\s+([A-Za-z_][\w-]*|[-+]?\d+(?:\.\d+)?)[.!? ]*(?:no markdown[.!? ]*)?",text.strip(),re.I)
    if not match:return None
    key,value=match.groups()
    # Unquoted identifiers in the user's natural-language request are
    # literal strings. Explicit numeric/boolean/null values use JSON types.
    if value in ("true","false","null") or re.fullmatch(r"-?\d+(?:\.\d+)?",value):
        try:value=json.loads(value)
        except ValueError:pass
    return {"type":"object","properties":{key:{"enum":[value]}},"required":[key],"additionalProperties":False}

def numeric_final(answer):
    """Accept a bare number, or an explicitly stated final numeric result."""
    text=answer.strip().replace("**","").replace("`","").strip()
    pattern=r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:\s*/\s*\d+)?"
    if re.fullmatch(pattern+r"\.?",text):
        return text.rstrip(".").replace(" ","")
    # Extract a declared conclusion, never an arbitrary last number.
    m=re.search(r"(?:final answer(?: is|:)?|(?:the )?answer is|(?:the )?answer:|(?:thus|therefore|so)[,: ]+the answer is)\s*("+pattern+r")\s*(?:[.!]|$)\s*$",text,re.I)
    if m:return m.group(1).replace(" ","")
    return None

def complete(url,messages,text,budget=320,thinking=False):
    with L.session(url):
        return _complete(url, messages, text, budget, thinking)

def _complete(url,messages,text,budget=320,thinking=False):
    contract=kind(text)
    if not contract:raise ValueError("No explicit output contract")
    if contract=="numeric":
        for attempt in range(2):
            m=[dict(x) for x in messages]
            m[0]["content"]+=" The user requests only a number or fraction. Give the numerical final answer without explanatory prose or units."
            p=L.prepare(url,m,max(128,budget),thinking)
            p.update(stream=False,temperature=.2 if thinking else .1)
            c=L._json(url,p,timeout=45 if thinking else 25)["choices"][0]
            answer=L.final_text(c["message"].get("content"))
            if L.answer_quality(answer,c.get("finish_reason")):
                result=numeric_final(answer)
                if result is not None:return result
        raise L.LocalInferenceError("The model did not produce a clear numerical final answer")
    source,target=translation_parts(text) if contract=="translation" else (None,None)
    schema=literal_object_schema(text) if contract=="json" else None
    for attempt in range(2):
        m=[dict(x) for x in messages]
        if contract=="json":
            m[0]["content"]+=" Return exactly the requested JSON object, with its specified keys and values. No Markdown or prose."
        else:
            m[0]["content"]+=" Translate into the requested language. Output only the translated text, not the original text or a label."
            if attempt and source and target:
                m=[{"role":"system","content":"Translate accurately. Return only the target-language translation."},
                   {"role":"user","content":f"{target} translation of the following phrase:\n{source}"}]
        p=L.prepare(url,m,max(128,budget),False)
        p.update(stream=False,temperature=.1 if contract=="json" else (.7 if attempt==0 else .2))
        if contract=="json":
            p["response_format"]=({"type":"json_schema","json_schema":{"name":"requested_object","strict":True,"schema":schema}}
                                  if schema else {"type":"json_object"})
        c=L._json(url,p,timeout=25)["choices"][0]
        answer=L.final_text(c["message"].get("content"))
        if not L.answer_quality(answer,c.get("finish_reason")):continue
        if contract=="json":
            try:
                obj=json.loads(answer)
                if isinstance(obj,dict):
                    if schema and (set(obj)!=set(schema["required"]) or any(
                        type(obj[k]) is not type(v["enum"][0]) or obj[k]!=v["enum"][0]
                        for k,v in schema["properties"].items())):
                        continue
                    return json.dumps(obj,ensure_ascii=False,separators=(",",":"))
            except (ValueError,TypeError):pass
        else:
            answer=clean_translation(answer,source)
            if not answer:continue
            # A returned source phrase without translation is a common
            # small-model error. Retry with a different prompt representation.
            if source and len(source)>5 and _same_text(answer,source):continue
            return answer
    raise L.LocalInferenceError("The model did not satisfy the requested output format")
