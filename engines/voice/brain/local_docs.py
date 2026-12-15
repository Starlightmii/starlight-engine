"""Read only the installed manual index for explicit command-knowledge queries."""
import re
import subprocess

QUERY=re.compile(r"^(?:please )?(?:which|what) (?:linux |unix |shell |terminal )?command\b",re.I)
STOP=set("which what linux unix shell terminal command commands the a an to that is are can could i you use does do for in on of current only answer with just name return".split())
STEM={"prints":"print","lists":"list","shows":"show","displays":"display","changes":"change","copies":"copy","moves":"move","removes":"remove","creates":"create","searches":"search"}

def lookup(text):
    if not QUERY.search(text.strip()):
        return ""
    q=re.split(r"[.!?]\s+(?:answer|return|output|give)\b",text,1,flags=re.I)[0]
    words=list(dict.fromkeys(STEM.get(w,w) for w in re.findall(r"[a-zA-Z]+",q.lower()) if w not in STOP and len(w)>2))
    if not words:return ""
    try:
        p=subprocess.run(["/usr/bin/apropos","-a","-s","1","--",*words[:5]],capture_output=True,text=True,timeout=2,check=False)
        lines=[l.strip() for l in p.stdout.splitlines() if re.match(r"^[a-zA-Z0-9_.+-]+\s*\(1\)\s*-",l)]
        return "\n".join(lines[:8])[:1600]
    except (OSError,subprocess.SubprocessError):
        return ""
