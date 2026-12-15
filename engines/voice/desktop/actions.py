"""Recognize explicit desktop requests from the current user, not model output."""
import re
from . import terminal,browser

ALIASES={
    "check gpu usage":"nvidia-smi","show gpu usage":"nvidia-smi",
    "check vram":"nvidia-smi","check ram":"free -h","show ram usage":"free -h",
    "check disk space":"df -h","show disk space":"df -h",
    "show system info":"uname -a","list disks":"lsblk","show cpu info":"lscpu",
}
_verbs="|".join(re.escape(verb).replace(r"\ ",r"[ _-]+") for verb in
                sorted((*browser.VERBS,*browser.ALIASES),key=len,reverse=True))
BROWSER=re.compile(r"^(?:please\s+)?(?:managed\s+)?browser\s+("+_verbs+r")(?:\s+(.+))?$",re.I)
COMMAND=re.compile(r"^(?:please\s+)?(?:terminal\s*:\s*|(?:run|execute)\s+(?:the\s+)?(?:terminal\s+)?command\s*:?\s*)(.+)$",re.I)
PLAN=re.compile(r"^(?:please\s+)?(?:terminal\s+plan\s+|(?:use|open)\s+(?:the\s+)?terminal\s+to\s+)(.+)$",re.I)

def parse_request(text):
    text=text.strip()
    text=re.sub(r"^(?:hey\s+)?(?:moonlight|zero two)\s*[,!:]\s*","",text,flags=re.I)
    low=text.lower()
    trimmed=low.rstrip("?.!")
    if trimmed in ALIASES:
        return ("terminal",ALIASES[trimmed])
    if trimmed in ("open browser","open the browser","open managed browser","launch browser"):
        return ("browser","open","")
    if trimmed in ("close browser","close the browser","close managed browser"):
        return ("browser","close","")
    m=BROWSER.fullmatch(text)
    if m:
        return ("browser",browser.canonical_verb(m.group(1)),(m.group(2) or "").strip())
    natural={"read current page":("read",""),"read the page":("read",""),
             "list browser links":("links",""),"go back in browser":("back",""),
             "go forward in browser":("forward",""),"open a new tab":("new tab",""),
             "show browser tabs":("tabs",""),"reload the page":("reload",""),
             "scroll down":("scroll","down"),"scroll up":("scroll","up")}
    if trimmed in natural:
        return ("browser",*natural[trimmed])
    m=re.fullmatch(r"(?:please\s+)?(?:search the web for|search on the browser for|search online for)\s+(.+)",text,re.I)
    if m:
        return ("browser","search",m.group(1))
    m=re.fullmatch(r"(?:please\s+)?(?:click|open)\s+(?:the\s+)?link\s+(.+)",text,re.I)
    if m:
        return ("browser","click",m.group(1))
    m=re.fullmatch(r"(?:please\s+)?open\s+(?:website\s+)?(youtube|github|wikipedia|google)(?:\s+in (?:the )?browser)?",text,re.I)
    if m:
        site={"youtube":"https://www.youtube.com/","github":"https://github.com/","wikipedia":"https://www.wikipedia.org/","google":"https://www.google.com/"}[m.group(1).lower()]
        return ("browser","open",site)
    m=re.match(r"^(?:please\s+)?open\s+(https?://\S+|www\.\S+)$",text,re.I)
    if m:
        return ("browser","open",m.group(1))
    m=COMMAND.fullmatch(text)
    if m:
        return ("terminal",m.group(1))
    m=re.match(r"^(?:please\s+)?(?:run|execute)\s+(.+)$",text,re.I)
    if m:
        try:
            argv=terminal.parse(m.group(1))
            if terminal.safe_argv(argv) is not None:
                return ("terminal",m.group(1))
        except ValueError:pass
    return None

def is_plan(text):
    return bool(PLAN.fullmatch(text.strip()))

def dispatch(text,speaker="starlight",persona="moonlight"):
    request=parse_request(text)
    if request is None:return None
    if speaker not in (None,"starlight"):
        return "Desktop controls are only available to the local owner."
    from brain import activity
    with activity.task(persona,"Desktop request"):
        with activity.tool("terminal" if request[0]=="terminal" else "browser "+request[1]) as step:
            try:
                if request[0]=="terminal":
                    result=terminal.request(request[1])
                    if result.get("kind")=="approval":step["status"]="approval"
                    elif result.get("returncode")!=0:step["status"]="error"
                    return terminal.render(result)
                result=browser.execute(request[1],request[2])
                if result.startswith(("The browser action failed","The managed browser is busy","The browser has not completed","The managed browser is closed","Managed browser unavailable")):
                    step["status"]="error"
                return result
            except (OSError,ValueError,RuntimeError) as e:
                step["status"]="error"
                return "Desktop request not completed: "+str(e)
            except Exception as e:
                step["status"]="error"
                return f"Desktop request failed ({type(e).__name__})."
