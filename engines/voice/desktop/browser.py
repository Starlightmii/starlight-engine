"""Isolated, owner-directed Chromium session (no access to the user's profile)."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor,TimeoutError
import functools
import importlib.util
import hashlib
import json
from pathlib import Path
import ipaddress
import os
import re
import shutil
import socket
import threading
import time
from urllib.parse import urlsplit,urlunsplit,urljoin,urlencode,unquote
from . import public_discovery

VERBS = ("open", "search", "read", "links", "click", "back", "forward",
         "reload", "scroll", "new tab", "tabs", "tab", "close tab", "close", "status")
ALIASES = {
    "goto": "open", "go to": "open", "navigate": "open",
    "go back": "back", "history back": "back", "go forward": "forward",
    "history forward": "forward", "refresh": "reload",
    "open tab": "new tab", "list tabs": "tabs", "show tabs": "tabs",
    "switch tab": "tab", "switch tabs": "tab", "select tab": "tab",
}
MAX_TABS = 12
READ_CHARS = 900
MAX_READ_PAGES = 20
NEEDS_VALUE = frozenset(("search", "click", "scroll", "tab"))


def canonical_verb(value, *, full_system=False):
    if not isinstance(value,str):raise ValueError("Browser action must be text")
    verb=" ".join(re.sub(r"[_-]+"," ",value.casefold()).split())
    verb=ALIASES.get(verb,verb)
    if verb not in VERBS and not (full_system and verb=="evaluate"):raise ValueError("Unsupported browser action")
    return verb


def tidy(value,limit=850):
    return " ".join(str(value).split())[:limit]

def normalize_url(value):
    value=value.strip()
    if not value or len(value)>1500 or any(c.isspace() or ord(c)<32 for c in value):
        raise ValueError("Provide one public HTTP or HTTPS URL")
    if "://" not in value:
        value="https://"+value
    u=urlsplit(value)
    if u.scheme not in ("http","https") or not u.hostname or u.username or u.password:
        raise ValueError("Only public HTTP/HTTPS links without credentials are supported")
    if u.port not in (None,80,443):
        raise ValueError("Only standard web ports are supported")
    host=u.hostname.rstrip(".").lower()
    if host=="localhost" or host.endswith((".localhost",".local",".internal",".home.arpa")):
        raise ValueError("Local and private network pages are not supported by the managed browser")
    try:
        if not ipaddress.ip_address(host).is_global:
            raise ValueError("Private or local addresses are not supported")
    except ValueError as e:
        if str(e).startswith("Private"):raise
        if not re.fullmatch(r"[a-z0-9.-]+",host) or "." not in host:
            raise ValueError("Provide a public website name")
    return urlunsplit((u.scheme,u.netloc,u.path or "/",u.query,u.fragment))

@functools.lru_cache(maxsize=256)
def _public_host(host,epoch):
    try:
        answers=socket.getaddrinfo(host,None,type=socket.SOCK_STREAM)
        return bool(answers) and all(ipaddress.ip_address(a[4][0].split("%")[0]).is_global for a in answers)
    except (OSError,ValueError):return False

def public_url(value):
    url=normalize_url(value)
    if not _public_host(urlsplit(url).hostname,int(time.monotonic()//60)):
        raise ValueError("Website is not resolvable to a public address")
    return url

class ManagedBrowser:
    def __init__(self,headless=None):
        self.headless=headless
        self.pw=None
        self.browser=None
        self.context=None
        self.page=None
        self.last_links=None
        self.discovery=None
    def available(self):
        return bool(shutil.which("chromium") and importlib.util.find_spec("playwright"))
    def _route(self,route):
        try:
            if route.request.method not in ("GET","HEAD"):
                route.abort();return
            public_url(route.request.url)
            # Chromium's request route does not rerun for all redirect hops.
            # Fetch exactly one response; never hand an automatic redirect
            # (including a subresource redirect) back to the browser.
            response=route.fetch(max_redirects=0,timeout=8000)
            try:
                if 300<=response.status<400 and (response.status!=304 or "location" in response.headers):
                    if route.request.is_navigation_request():
                        route.fulfill(status=451,content_type="text/plain",
                                      body="Starlight blocked a website redirect.")
                    else:route.abort()
                    return
                route.fulfill(response=response)
            finally:
                response.dispose()
        except Exception:
            try:route.abort()
            except Exception:pass
    def _executable(self):
        return shutil.which("chromium")
    def _launch_options(self):
        return {"args":["--disable-gpu","--disable-dev-shm-usage"]}
    def _context_options(self):
        return {"accept_downloads":False,"service_workers":"block"}
    def _configure_context(self):
        self.context.route("**/*",self._route)
        if hasattr(self.context,"route_web_socket"):
            self.context.route_web_socket("**/*",lambda ws:ws.close())
    def _normalize_url(self,value):
        return normalize_url(value)
    def _destination(self,value):
        return public_url(value)
    def _argument_limit(self,verb):
        return 1500
    def start(self):
        if self.browser and self.browser.is_connected():
            if self.page is None or self.page.is_closed():
                self.page=next(iter(self.context.pages),None) or self.context.new_page()
            return
        self.close()
        if not self.available():raise ValueError("Managed browser unavailable: install Chromium and the Playwright Python package.")
        from playwright.sync_api import sync_playwright
        self.pw=sync_playwright().start()
        try:
            headless=self.headless if self.headless is not None else True
            self.browser=self.pw.chromium.launch(executable_path=self._executable(),
                headless=headless,chromium_sandbox=True,**self._launch_options())
            self.context=self.browser.new_context(**self._context_options())
            self.context.set_default_timeout(5000)
            self.context.set_default_navigation_timeout(12000)
            self._configure_context()
            self.page=self.context.new_page()
        except Exception:
            self.close()
            raise
    def close(self):
        for obj,method in ((self.context,"close"),(self.browser,"close"),(self.pw,"stop")):
            if obj:
                try:getattr(obj,method)()
                except Exception:pass
        self.page=self.context=self.browser=self.pw=None
        self.last_links=None
        self.discovery=None
        return "Closed the managed browser. Your normal browser was not changed."
    def status(self):
        if not self.available():
            raise ValueError("Managed browser unavailable: install Chromium and the Playwright Python package.")
        if not self.browser or not self.browser.is_connected():
            return "Browser control is available. The separate Chromium session is closed."
        return f"Managed browser is open with {len(self.context.pages)} tabs."
    def describe(self):
        return f"Page: {tidy(self.page.title(),140) or 'Untitled'}. URL: {tidy(self.page.url,220)}"
    def goto(self,url):
        self.last_links=None
        response=self.page.goto(self._destination(url),wait_until="domcontentloaded")
        if response is not None and response.status>=400:
            if response.status==451 and self.page.locator("body").inner_text(timeout=1000)=="Starlight blocked a website redirect.":
                raise ValueError("The website tried to redirect. Open its final public URL directly.")
            raise ValueError(f"Website returned HTTP {response.status}. "+self.describe())
        return "Opened. "+self.describe()
    def links(self):
        # Fixed inspection only; never execute page-provided JavaScript.
        links=[]
        for loc in self.page.locator("a[href]").all()[:100]:
            try:
                if not loc.is_visible():continue
                label=tidy(loc.inner_text(timeout=300),100)
                href=loc.get_attribute("href",timeout=300)
                if label and href and not href.startswith(("#","javascript:","mailto:")):
                    url=urljoin(self.page.url,href)
                    try:self._normalize_url(url)
                    except ValueError:continue
                    if (label,url) not in links:links.append((label,url))
            except Exception:continue
            if len(links)>=15:break
        return links
    def discovery_text(self,labels_only=False):
        if not self.discovery:return "Wikipedia: no matching articles."
        lines=["Wikipedia articles (public reference, not a whole-web search):"]
        for i,result in enumerate(self.discovery,1):
            excerpt=(" — "+result.excerpt) if result.excerpt and not labels_only else ""
            lines.append(f"{i}. {result.title}{excerpt} | {result.url}")
        lines.append("Use browser click NUMBER to open an article.")
        return "\n".join(lines)

    def discovery_link(self,value):
        if re.fullmatch(r"[0-9]{1,2}",value):
            index=int(value)
            matches=[self.discovery[index-1]] if 1<=index<=len(self.discovery) else []
        else:
            matches=[result for result in self.discovery if result.title.casefold()==value.casefold()]
        if len(matches)!=1:raise ValueError("Choose a number or exact title from the Wikipedia results")
        return matches[0].url

    def action(self,verb,arg=""):
        verb=canonical_verb(verb)
        if not isinstance(arg,str):raise ValueError("Browser value must be text")
        arg=arg.strip()
        if len(arg)>self._argument_limit(verb):raise ValueError("The browser value is too long")
        if verb in NEEDS_VALUE and not arg:raise ValueError(f"Provide a value for browser {verb}")
        if arg and verb not in ("open","new tab","read","close tab") and verb not in NEEDS_VALUE:
            raise ValueError(f"Browser {verb} does not use a value")
        if verb=="status":
            status=self.status()
            if self.discovery is not None:status+=" Wikipedia search results are available."
            return status
        if verb=="close":return self.close()
        if verb in ("open","new tab") and arg:
            # Validate before starting a browser or creating a tab.
            self._normalize_url(arg)
        if verb=="search" and public_discovery.is_wikipedia_query(arg):
            self.discovery=None
            self.discovery=public_discovery.search_wikipedia(arg.partition(":")[2])
            return self.discovery_text()
        if self.discovery is not None:
            if verb=="read":
                if arg not in ("","1"):raise ValueError("Wikipedia results fit in one text part")
                return self.discovery_text()
            if verb=="links":
                return self.discovery_text(labels_only=True)
            if verb=="click":
                destination=self.discovery_link(arg)
                self.start()
                self.discovery=None
                return self.goto(destination)
            if verb in ("open","search","new tab","tab","back","forward","reload","close tab"):
                self.discovery=None
        if verb=="search" and len(arg)>300:
            raise ValueError("Provide a public search query of 300 characters or fewer")
        if verb not in ("open","search","new tab") and (not self.browser or not self.browser.is_connected()):
            raise ValueError("The managed browser is closed. Say browser open followed by a website first.")
        self.start()
        if verb=="open":
            return self.goto(arg) if arg else "Opened a separate managed Chromium window."
        if verb=="search":
            return self.goto("https://duckduckgo.com/?"+urlencode({"q":arg[:300]}))
        if verb=="read":
            if arg and not re.fullmatch(r"[0-9]{1,2}",arg):
                raise ValueError("Choose a visible-text page number, e.g. browser read 2")
            part=int(arg) if arg else 1
            if not 1<=part<=MAX_READ_PAGES:raise ValueError(f"Choose a text page from 1 to {MAX_READ_PAGES}")
            content=tidy(self.page.locator("body").inner_text(timeout=4000),READ_CHARS*MAX_READ_PAGES+1)
            total=max(1,min(MAX_READ_PAGES,(len(content)+READ_CHARS-1)//READ_CHARS))
            if part>total:raise ValueError(f"This page has only {total} text parts")
            excerpt=content[(part-1)*READ_CHARS:part*READ_CHARS].strip()
            more=f" Use browser read {part+1} to continue." if part<total else ""
            if part==MAX_READ_PAGES and len(content)>READ_CHARS*MAX_READ_PAGES:more=" Text limit reached."
            return self.describe()+f" Visible page text ({part}/{total}): "+(excerpt or "No visible text.")+more
        if verb=="links":
            links=self.links()
            self.last_links=(self.page,self.page.url,links)
            return "Links: "+("; ".join(f"{i+1}. {label}" for i,(label,_) in enumerate(links)) or "No visible links.")
        if verb=="click":
            if re.fullmatch(r"[0-9]{1,2}",arg):
                # A number refers to the exact list shown, never a newly reordered link.
                if not self.last_links or self.last_links[:2]!=(self.page,self.page.url):
                    raise ValueError("Run browser links first to show numbered links on this page")
                links=self.last_links[2]
                index=int(arg)
                if not 1<=index<=len(links):raise ValueError("Choose a link number from browser links")
                return self.goto(links[index-1][1])
            matches=[u for label,u in self.links() if label.casefold()==arg.casefold()]
            if len(matches)!=1:
                raise ValueError("Use the exact visible link label or a displayed number from browser links.")
            return self.goto(matches[0])
        if verb in ("back","forward","reload"):
            self.last_links=None
            previous=self.page.url
            if verb=="back":response=self.page.go_back(wait_until="domcontentloaded")
            elif verb=="forward":response=self.page.go_forward(wait_until="domcontentloaded")
            else:response=self.page.reload(wait_until="domcontentloaded")
            if verb!="reload" and response is None and self.page.url==previous:
                raise ValueError(f"No {verb} history for this tab")
            return self.describe()
        if verb=="scroll":
            if arg not in ("up","down"):raise ValueError("Say browser scroll up or browser scroll down")
            self.page.mouse.wheel(0,700 if arg=="down" else -700)
            return f"Scrolled {arg}."
        if verb=="new tab":
            if len(self.context.pages)>=MAX_TABS:raise ValueError(f"At most {MAX_TABS} managed tabs; close one first")
            if arg:self._destination(arg)
            self.last_links=None
            self.page=self.context.new_page()
            return self.goto(arg) if arg else "Opened a new blank tab."
        if verb=="tabs":
            return "; ".join(f"{i+1}. {tidy(p.title(),90) or 'Blank'}"+(" (current)" if p==self.page else "") for i,p in enumerate(self.context.pages[:MAX_TABS]))
        if verb in ("tab","close tab"):
            pages=self.context.pages
            if verb=="close tab" and not arg:
                target=self.page
            else:
                if not re.fullmatch(r"[0-9]{1,2}",arg) or not 1<=int(arg)<=len(pages):
                    raise ValueError("Choose an existing tab number from browser tabs")
                target=pages[int(arg)-1]
            self.last_links=None
            if verb=="close tab":
                if len(pages)==1:return self.close()
                target.close()
                if target==self.page:
                    self.page=self.context.pages[min(pages.index(target),len(self.context.pages)-1)]
            else:self.page=target
            self.page.bring_to_front()
            return ("Closed tab. " if verb=="close tab" else "Switched tab. ")+self.describe()
        raise ValueError("Unsupported browser action")


# Owner Full browsing uses a different disposable Chrome process/profile.
# Policy is supplied by the trusted dispatcher, never by model arguments.
EVALUATE_CHARS = 8000
EVALUATE_TIMEOUT_MS = 3000
EVALUATE_RESULT_CHARS = 4000
FULL_ACTION_TIMEOUT = 35


class BrowserExecutionUncertain(RuntimeError):
    execution_uncertain = True
    execution_started = True
    retry_original = False

    def __init__(self, message, *, stage="evaluation", error_code="browser_outcome_uncertain"):
        super().__init__(message)
        self.stage = stage
        self.error_code = error_code


def _full_error(message, *, code="browser_preflight", error_type="ValueError",
                stage="preflight", started=False):
    return {"status":"error", "error":str(message)[:1600],
            "error_code":code, "error_type":error_type, "stage":stage,
            "execution_started":started, "verified":False, "environment":"host",
            "browser":"chrome", "application":"Google Chrome", "separate_profile":True}


def _evaluation_failure_code(error, elapsed_ms, deadline_ms):
    text=str(error).casefold()
    if any(word in text for word in ("timed out","timeout","terminated")):
        return "browser_evaluation_timeout"
    # Chrome 159 reports its execution deadline as a generic Internal error.
    # Only identify that observed case once our actual CDP deadline elapsed;
    # an earlier internal error or other transport failure remains uncertain.
    if ("protocol error (runtime.evaluate): internal error" in text
            and elapsed_ms>=deadline_ms):
        return "browser_evaluation_timeout"
    return "browser_evaluation_transport"


def _evaluation_script(expression):
    # Runtime.evaluate timeout terminates synchronous execution. awaitPromise
    # alone has no deadline; race the returned promise against an explicit timer.
    # https://github.com/ChromeDevTools/devtools-protocol/blob/master/pdl/js_protocol.pdl
    template = r"""(async () => {
        let timer;
        const work = async () => {
            const subject = (
@@EXPRESSION@@
            );
            const output = typeof subject === 'function' ? subject() : subject;
            const value = await output;
            const encoded = JSON.stringify(value);
            if (encoded === undefined) return {kind:'undefined',value:null,truncated:false};
            if (encoded.length > @@CAP@@)
                return {kind:'value',value:{preview:encoded.slice(0,@@CAP@@),
                    original_characters:encoded.length},truncated:true};
            return {kind:'value',value:JSON.parse(encoded),truncated:false};
        };
        try {
            return await Promise.race([
                new Promise(resolve => {
                    timer = setTimeout(() => resolve({kind:'timeout'}), @@TIMEOUT@@);
                }),
                work()
            ]);
        } finally {
            clearTimeout(timer);
        }
    })()"""
    return (template.replace("@@TIMEOUT@@",str(EVALUATE_TIMEOUT_MS))
            .replace("@@CAP@@",str(EVALUATE_RESULT_CHARS))
            .replace("@@EXPRESSION@@",expression))


class FullManagedBrowser(ManagedBrowser):
    def __init__(self, headless=True):
        super().__init__(headless=headless)
        self.cwd = None
        self._execution_started = False

    def _executable(self):
        from .artifacts import _launcher
        return _launcher("chrome")

    def available(self):
        try:
            return bool(importlib.util.find_spec("playwright") and self._executable())
        except (OSError, ValueError):
            return False

    def _launch_options(self):
        return {"timeout":20000, "args":["--enable-automation","--no-first-run",
                "--no-default-browser-check","--disable-dev-shm-usage"]}

    def _context_options(self):
        return {"accept_downloads":False,"service_workers":"allow"}

    def _configure_context(self):
        # Full owner authority uses normal browser networking, including local
        # development servers, methods, redirects, WebSockets and subresources.
        # Chrome's own origin/CSP/HTTPS policies and renderer sandbox stay active.
        pass

    def _argument_limit(self, verb):
        return EVALUATE_CHARS if verb=="evaluate" else 4096

    def _target(self, value):
        from .artifacts import is_local_file, resolve_file
        if not isinstance(value,str) or not value.strip() or len(value)>4096:
            raise ValueError("Provide an HTTP(S) URL or an existing saved HTML file")
        value=value.strip()
        if any(ord(char)<32 for char in value):
            raise ValueError("Control characters are not allowed in a browser target")
        local=is_local_file(value)
        if "://" not in value and Path(value).suffix.lower() in (".html",".htm"):
            local=local or (self.cwd is not None and (self.cwd/value).is_file())
        if local:
            if value.lower().startswith("file:"):
                parsed=urlsplit(value)
                if parsed.netloc not in ("","localhost") or parsed.query:
                    raise ValueError("Provide a local file URL without a query")
                decoded=unquote(parsed.path)
                if not Path(decoded).is_absolute():
                    raise ValueError("A file URL must contain an absolute path")
                value=decoded
            if value=="/workspace" or value.startswith("/workspace/"):
                value=str(self.cwd/value.removeprefix("/workspace/")) if value!="/workspace" else str(self.cwd)
            else:
                candidate=Path(value).expanduser()
                value=str(candidate if candidate.is_absolute() else self.cwd/candidate)
            selected=resolve_file(value)
            return {"url":selected.as_uri(),"path":selected}
        if any(char.isspace() for char in value):
            raise ValueError("Whitespace is not allowed in an HTTP(S) URL")
        if "://" not in value:
            prefix="http://" if value.startswith(("localhost:","localhost/","127.","[::1]")) or value=="localhost" else "https://"
            value=prefix+value
        parsed=urlsplit(value)
        if parsed.scheme not in ("http","https") or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Provide an HTTP(S) URL without embedded credentials")
        parsed.port  # Validate the port while permitting local development ports.
        return {"url":urlunsplit((parsed.scheme,parsed.netloc,parsed.path or "/",parsed.query,parsed.fragment))}

    def _normalize_url(self,value):
        return self._target(value)["url"]

    def _destination(self,value):
        return self._normalize_url(value)

    def _receipt(self,result,*,status="observed",verified=True,**extra):
        reply={"result":result,"status":status,"verified":verified,
               "environment":"host","browser":"chrome","application":"Google Chrome",
               "separate_profile":True,"headless":True,
               "execution_started":self._execution_started}
        if self.page is not None:
            reply["url"]=self.page.url
        reply.update(extra)
        return reply

    def start(self):
        if not self.available():
            raise ValueError("Owner Full browser requires installed Google Chrome and Playwright")
        self._execution_started=True
        return super().start()

    def close(self):
        errors=[]
        for attr,method in (("context","close"),("browser","close"),("pw","stop")):
            obj=getattr(self,attr,None)
            if obj is not None:
                self._execution_started=True
                try:
                    getattr(obj,method)()
                    setattr(self,attr,None)
                except Exception as exc:
                    errors.append(type(exc).__name__)
        self.page=None
        self.last_links=self.discovery=None
        if errors:
            raise BrowserExecutionUncertain("Owned browser cleanup was not confirmed.",
                                             stage="close",error_code="browser_close_uncertain")
        return "Closed the separate owner Full Google Chrome session."

    def status(self):
        if not self.available():
            raise ValueError("Owner Full browser requires installed Google Chrome and Playwright")
        if not self.browser or not self.browser.is_connected():
            return "Owner Full browser is available; its separate Google Chrome session is closed."
        return f"Owner Full Google Chrome session has {len(self.context.pages)} tabs."

    def goto(self,value):
        from .artifacts import MAX_HTML_BYTES
        target=self._target(value)
        path=target.get("path")
        digest=None
        if path is not None:
            with path.open("rb") as stream:
                data=stream.read(MAX_HTML_BYTES+1)
            if len(data)>MAX_HTML_BYTES:
                raise ValueError("HTML exceeds the 16 MiB artifact limit")
            digest=hashlib.sha256(data).hexdigest()
        self.last_links=None
        self._execution_started=True
        response=self.page.goto(target["url"],wait_until="domcontentloaded")
        if response is not None and response.status>=400:
            return _full_error(f"Website returned HTTP {response.status}.",
                               code="http_error",stage="navigation",started=True)
        extra={}
        if path is not None:
            with path.open("rb") as stream:
                after=stream.read(MAX_HTML_BYTES+1)
            if hashlib.sha256(after).hexdigest()!=digest:
                return _full_error("The local file changed during navigation; inspect before continuing.",
                                   code="artifact_changed",stage="navigation",started=True)
            if self.page.url.split("#",1)[0]!=target["url"]:
                return _full_error("The local page navigated away from the saved artifact.",
                                   code="navigation_changed",stage="navigation",started=True)
            extra={"path":str(path),"sha256":digest,"bytes":len(data)}
        return self._receipt("Opened. "+self.describe(),status="opened",**extra)

    def _visible_links(self, query):
        # Full owner sessions only. One bounded snapshot per poll avoids hundreds
        # of round trips on client-rendered, late-loading results pages.
        if not self.browser or not self.browser.is_connected() or not self.page or self.page.is_closed():
            raise ValueError("Open a page before listing links")
        if len(query)>200:
            raise ValueError("Use a link text or URL fragment of at most 200 characters")
        self.last_links=None
        page=self.page
        url=page.url
        deadline=time.monotonic()+3.5
        script="""(nodes, needle) => {
            const out = [], seen = new Set();
            needle = needle.toLowerCase();
            for (const a of nodes.slice(0, 500)) {
                const href = a.href;
                if (typeof href !== "string" || href.length > 1500 || seen.has(href) ||
                    !/^https?:[/][/]/i.test(href) || a.getAttribute("href").startsWith("#")) continue;
                const name = (a.innerText || a.getAttribute("aria-label") || a.title || "").trim().slice(0, 150);
                if (!name || !(name+" "+href).toLowerCase().includes(needle)) continue;
                seen.add(href);
                out.push([name,href]);
                if (out.length === 32) break;
            }
            return out;
        }"""
        while True:
            rows=page.locator("a[href]:visible").evaluate_all(script,query)
            if page.url!=url:
                raise ValueError("The page changed while inspecting links. Request a fresh list.")
            links=[]
            lines=[]
            size=0
            for label,href in rows[:32]:
                try:
                    parsed=urlsplit(href)
                    if (parsed.scheme not in ("http","https") or not parsed.hostname
                            or "@" in parsed.netloc or any(c.isspace() or ord(c)<32 for c in href)):
                        continue
                    parsed.port
                except (TypeError,ValueError):
                    continue
                label=tidy(label,100)
                line=f"{len(links)+1}. {label} | {href}"
                if size+len(line)>1800:
                    continue
                size+=len(line)+1
                links.append((label,href))
                lines.append(line)
                if len(links)==15:
                    break
            if links or time.monotonic()>=deadline:
                break
            page.wait_for_timeout(200)
        self.last_links=(page,url,links)
        return self._receipt("Links:\n"+"\n".join(lines) if links else
                             "No matching visible HTTP(S) links. Inspect page text or refine the filter.",
                             link_count=len(links))

    def evaluate(self,expression):
        cdp=self.context.new_cdp_session(self.page)
        try:
            self._execution_started=True
            # Let the explicit promise deadline settle before CDP terminates
            # synchronous execution, avoiding a race between the two bounds.
            deadline_ms=EVALUATE_TIMEOUT_MS+250
            begin=time.monotonic()
            try:
                response=cdp.send("Runtime.evaluate",{
                    "expression":_evaluation_script(expression),
                    "awaitPromise":True,"returnByValue":True,"silent":True,
                    "timeout":deadline_ms,"disableBreaks":True,
                    "allowUnsafeEvalBlockedByCSP":False})
            except Exception as exc:
                code=_evaluation_failure_code(exc,(time.monotonic()-begin)*1000,deadline_ms)
                raise BrowserExecutionUncertain(
                    "Browser evaluation did not return a confirmed outcome; do not replay it.",
                    error_code=code) from exc
            details=response.get("exceptionDetails")
            if details:
                exception=details.get("exception",{})
                message=exception.get("description") or exception.get("value") or details.get("text","JavaScript exception")
                if "terminated" in str(message).casefold():
                    raise BrowserExecutionUncertain("Browser evaluation reached its execution time limit.",
                                                     error_code="browser_evaluation_timeout")
                return _full_error(message,code="javascript_exception",
                                   error_type=exception.get("className","JavaScriptError"),
                                   stage="evaluation",started=True)
            payload=response.get("result",{}).get("value")
            if not isinstance(payload,dict) or payload.get("kind") not in ("value","undefined","timeout"):
                raise BrowserExecutionUncertain("Browser evaluation returned an unrecognized outcome.")
            if payload["kind"]=="timeout":
                raise BrowserExecutionUncertain(
                    "Browser evaluation promise did not settle within its time limit; do not replay it.",
                    error_code="browser_evaluation_timeout")
            return self._receipt(payload.get("value"),status="evaluated",
                                 stage="evaluation",truncated=bool(payload.get("truncated")),
                                 value_type="undefined" if payload["kind"]=="undefined" else "json")
        finally:
            try:
                cdp.detach()
            except Exception:
                # The operation outcome above is retained; detachment only
                # releases this owned inspection channel, not the page or task.
                pass

    def action(self,verb,arg="",*,cwd=None):
        self._execution_started=False
        try:
            verb=canonical_verb(verb,full_system=True)
            if not isinstance(arg,str):
                raise ValueError("Browser value must be text")
            arg=arg.strip()
            if len(arg)>self._argument_limit(verb):
                raise ValueError("The browser value is too long")
            from brain import workspace
            base=Path(cwd) if cwd is not None else workspace.root()
            self.cwd=base.expanduser().resolve(strict=True)
            if not self.cwd.is_dir():
                raise ValueError("Browser cwd must be an existing directory")
            if verb in ("open","new tab") and arg:
                self._target(arg)
            if verb=="evaluate":
                if not arg:
                    raise ValueError("Provide a JavaScript expression or zero-argument function")
                if not self.browser or not self.browser.is_connected() or not self.page or self.page.is_closed():
                    raise ValueError("Open a page in the owner Full browser before evaluating")
        except (OSError,ValueError,TypeError) as exc:
            return _full_error(exc,error_type=type(exc).__name__)
        try:
            if verb=="evaluate":
                return self.evaluate(arg)
            if verb=="links" and self.discovery is None:
                return self._visible_links(arg)
            result=super().action(verb,arg)
            if isinstance(result,dict):
                return result
            return self._receipt(result,status="closed" if verb=="close" else "observed")
        except BrowserExecutionUncertain:
            raise
        except ValueError as exc:
            return _full_error(exc,code="browser_argument_error",error_type=type(exc).__name__,
                               stage="action" if self._execution_started else "preflight",
                               started=self._execution_started)
        except Exception as exc:
            if not self._execution_started:
                return _full_error(f"Browser preflight failed ({type(exc).__name__}).",
                                   code="browser_unavailable",error_type=type(exc).__name__)
            raise BrowserExecutionUncertain(
                "The owner Full browser action has an unconfirmed outcome; do not replay it.",
                stage="navigation" if verb in ("open","new tab","search") else "action") from exc


# Playwright's sync objects must stay on one owning thread across voice turns.
_session=ManagedBrowser()
_full_session=FullManagedBrowser()
_pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix="starlight-browser")
_lock=threading.Lock()
_inflight=None

def execute_result(verb,arg="",*,full_system=False,cwd=None):
    global _inflight
    if not isinstance(full_system,bool):
        return _full_error("Browser policy must be a trusted boolean",code="browser_policy")
    if full_system:
        with _lock:
            if _inflight is not None and not _inflight.done():
                reply=_full_error("The browser worker is busy. No additional action was queued.",
                                  code="browser_busy")
                reply["retry_original"]=False
                return reply
            _inflight=_pool.submit(_full_session.action,verb,arg,cwd=cwd)
            f=_inflight
        try:
            return f.result(timeout=FULL_ACTION_TIMEOUT)
        except BrowserExecutionUncertain:
            raise
        except TimeoutError as exc:
            raise BrowserExecutionUncertain(
                "The browser worker is still executing. No replacement or replay was started.",
                stage="worker",error_code="browser_worker_timeout") from exc
        except Exception as exc:
            raise BrowserExecutionUncertain("The browser worker lost the operation outcome.",
                                             stage="worker") from exc
    with _lock:
        if _inflight is not None and not _inflight.done():
            return {"error":"The managed browser is busy. No additional action was queued."}
        _inflight=_pool.submit(_session.action,verb,arg)
        f=_inflight
    try:return {"result":f.result(timeout=25)}
    except TimeoutError:return {"error":"The browser has not completed the action yet. Check browser status after it finishes."}
    except ValueError as e:return {"error":str(e)}
    except Exception as e:return {"error":f"The browser action failed ({type(e).__name__}). No success is assumed."}


def execute(verb,arg=""):
    reply=execute_result(verb,arg)
    return reply.get("result",reply.get("error","Browser response unavailable"))
