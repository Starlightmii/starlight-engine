"""Turn-owned conversational feedback, independent of inference and synthesis.

Only a validated next action or an observed operation receipt can supply
a specific claim. No raw command, path, output or hidden reasoning enters
the public status. Feedback begins with a real model-selected action, not a timer-based
acknowledgment. This observer never dispatches tools.
"""
from __future__ import annotations
import re
import threading
import time
from pathlib import PurePath
from .progress import observed_failure

FIRST_ACK=1.6
MIN_GAP=6.0
EVENT_GRACE=.65
STALL_AFTER=18.0
MAX_UPDATES=5
MAX_AGE=14.0

_LOCK=threading.RLock()
_ACTIVE=set()

# These are descriptions of real capabilities selected by the model, not
# an intent router or alternative implementation of any tool.
_NAMES={"write_file":"save","edit_file":"edit","terminal":"command",
        "open_terminal":"terminal","launch_app":"launch","close_app":"close",
        "browser":"browser","open_web":"browser","play_media":"media",
        "network_speed":"network","read_file":"read","list_files":"read",
        "find_apps":"read","process":"process","workspace_process":"process",
        "os_control":"desktop","alarms":"alarm","system_care":"diagnostics",
        "canvas":"canvas","screen_vision":"screen","briefing":"briefing"}
_EXT={".py":"Python script",".js":"JavaScript file",".html":"HTML page",
      ".css":"stylesheet",".json":"JSON file",".sh":"shell script",
      ".md":"document",".txt":"text file",".csv":"data file"}
def _kind(args):
    path=args.get("path","") if isinstance(args,dict) else ""
    return _EXT.get(PurePath(path).suffix.lower(),"file") if isinstance(path,str) else "file"

def action_description(name,args):
    kind=_kind(args)
    if name=="write_file":return "save:"+kind,"I'll put the "+kind+" together.","I'm preparing the "+kind+"."
    if name=="edit_file":return "edit:"+kind,"I'll make the changes to the "+kind+".","I'm applying changes to the "+kind+"."
    choices={
        "terminal":("I'll run the command now.","I'm waiting for the command to return."),
        "open_terminal":("I'll start it in the terminal.","I'm waiting for the terminal to start."),
        "launch_app":("I'll open the application.","I'm waiting for the application to open."),
        "close_app":("I'll close the application.","I'm waiting for the application to close."),
        "browser":("I'll check the browser.","I'm waiting for the browser."),
        "open_web":("I'll open the page.","I'm waiting for the browser."),
        "play_media":("I'll start playback.","I'm waiting for playback confirmation."),
        "network_speed":("I'll measure the connection.","The connection measurement is running."),
        "process":("I'll check the program.","I'm waiting for the process result."),
        "workspace_process":("I'll check the program.","I'm waiting for the process result."),
        "read_file":("I'll inspect the file first.","I'm reading the requested information."),
        "list_files":("I'll look at the available files.","I'm inspecting the available files."),
        "find_apps":("I'll check the installed applications.","I'm checking the installed applications."),
        "os_control":("I'll check the desktop setting.","I'm checking the desktop state."),
        "alarms":("I'll check your alarms.","I'm checking the alarm schedule."),
        "system_care":("I'll check the PC first.","I'm checking the system diagnostics."),
        "canvas":("I'll update the Canvas.","I'm putting that on the Canvas."),
        "screen_vision":("I'll take a look at the screen.","I'm reading the screen."),
        "briefing":("I'll put the briefing together.","I'm gathering the briefing."),
    }
    if name not in choices:return None
    if name in ("process","workspace_process") and args.get("action")=="preview":
        return "preview","I'll try the program before opening it.","The program preview is running."
    start,status=choices[name]
    return name,start,status

# Model-authored visible next-action sentences are optional, and only used
# before any receipt exists. Never use reasoning_content, tool outputs,
# paths, code, digits, or an assertion of completion as public commentary.
_PLAN_VERBS={
    "write_file":r"(?:write|create|build|make|draft|save|put together)",
    "edit_file":r"(?:edit|fix|update|adjust|change|revise|modify)",
    "terminal":r"(?:run|execute|test|check)",
    "open_terminal":r"(?:open|start|launch|run)",
    "launch_app":r"(?:open|start|launch)",
    "read_file":r"(?:read|inspect|check|look at)",
    "browser":r"(?:open|inspect|check|look at|browse|search)",
    "open_web":r"(?:open|visit|check)",
    "screen_vision":r"(?:check|read|scan|look at|inspect|capture|describe)",
    "briefing":r"(?:prepare|build|gather|put together|summari[sz]e|check)",
}
def public_plan(name,text):
    if name not in _PLAN_VERBS or not isinstance(text,str):return None
    s=text.strip().replace("\u2019","'")
    if not 12<=len(s)<=100 or not 3<=len(s.split())<=14:return None
    if not re.fullmatch(r"[A-Za-z][A-Za-z ',!-]*[.!]?",s):return None
    if re.search(r"\b(?:password|secret|token|credential|key|because|think|reason|already|done|finished|successful|verified)\b",s,re.I):return None
    if not re.match(r"^(?:I'll|I will|Let me|I'm going to)\s+"+_PLAN_VERBS[name]+r"\b",s,re.I):return None
    return s if s.endswith((".","!")) else s+"."

def milestone(name,args,result,receipt):
    if receipt.get("status") in ("cancelled","approval"):return None
    failure=observed_failure(name,result,receipt)
    if failure:return "failure:"+name,failure,3
    if receipt.get("status")!="completed":return None
    if name in ("write_file","edit_file") and result.get("path"):
        kind=_kind(args)
        return name+":"+kind,("I've saved the "+kind+"." if name=="write_file" else "I've updated the "+kind+"."),2
    if name=="terminal" and type(result.get("returncode")) is int and result["returncode"]==0:
        if result.get("limited") or result.get("output_incomplete"):return None
        for check in ("output_check","format_check"):
            if isinstance(result.get(check),dict) and result[check].get("matched") is False:return None
        return "command:ok","The command finished successfully.",2
    if name=="open_terminal" and result.get("window_verified") is True and result.get("verified") is True:
        if result.get("child_state")=="started":return "terminal:started","The terminal opened and the command started.",2
        if result.get("child_state")=="exited":return "terminal:exited","The terminal command exited successfully.",2
    if name=="launch_app" and result.get("window_verified") is True:return "window:opened","The application window is open.",2
    if name=="close_app" and result.get("closed") is True:return "window:closed","The application is closed.",2
    if name=="canvas" and result.get("verified") is True and result.get("status")=="completed":
        return "canvas:updated","The Canvas is updated.",2
    if name=="screen_vision" and result.get("verified") is True and result.get("status")=="completed":
        return "screen:observed","The screen was checked.",2
    if name=="briefing" and result.get("verified") is True and result.get("status")=="completed":
        return "briefing:ready","The briefing is ready.",2
    if name in ("open_web","play_media","media") and result.get("playback_verified") is True:return "media:playing","Playback is confirmed.",2
    if name=="open_web" and result.get("verified") is True and result.get("page_title_verified") is True:return "page:opened","The page is open.",2
    if name=="process" and result.get("runtime_tested") is True and result.get("verification_state")=="passed":return "preview:passed","The program passed its preview checks.",2
    return None

def strict_output(text):
    # An explicit request for an exact/only answer takes precedence over
    # companion narration. This is a presentation gate, not a tool router.
    if not isinstance(text,str):return False
    return bool(re.search(r"\b(?:reply|answer|respond|say|output)\s+(?:with\s+)?(?:only|exactly|this exact)\b|\b(?:no|without)\s+(?:progress|extra commentary|extra words|updates)\b",text,re.I))

def status_request(text):
    if not isinstance(text,str):return False
    q=" ".join(text.lower().replace("\u2019","'").strip().rstrip("?! .").split())
    # Explicit status-only control during an active turn. Compound requests
    # and ordinary chat still go through the native model-driven agent.
    return q in {"how's the work going","how is the work going","how's it going",
        "how is it going","what are you doing","what are you doing now",
        "what's the status","what is the status","status of current task",
        "how much is done","how much progress","are you still working",
        "kaam kahan tak hua","kitna kaam hua","kya kar rahi ho"}

class ConversationFeedback:
    def __init__(self,notify,cancelled,persona="moonlight",*,enabled=True,
                 speak=False,first_ack=FIRST_ACK,min_gap=MIN_GAP,grace=EVENT_GRACE,
                 stall_after=STALL_AFTER,max_updates=MAX_UPDATES):
        self.notify=notify;self.cancelled=cancelled;self.persona=persona
        self.enabled=bool(enabled and notify);self.speak=bool(speak)
        self.first_ack=first_ack;self.min_gap=min_gap;self.grace=grace
        self.stall_after=stall_after;self.max_updates=max_updates
        self.cv=threading.Condition()
        self.closed=False;self.thread=None
        self.start=time.monotonic();self.phase_at=self.start
        self.phase="thinking";self.phase_text="I'm working out the next step."
        self.fact=None;self.pending=None;self.last=None;self.seen=set()
        self.delivered=0;self.stall_used=False;self.receipts=0
        self.first_ms=None
    def __enter__(self):
        if self.enabled:
            with _LOCK:_ACTIVE.add(self)
            self.thread=threading.Thread(target=self._run,name="conversation-feedback",daemon=True)
            self.thread.start()
        return self
    def __exit__(self,*exc):
        self.close()
    def close(self):
        with self.cv:
            self.closed=True;self.pending=None;self.cv.notify_all()
        with _LOCK:_ACTIVE.discard(self)
    def _is_cancelled(self):
        try:return bool(self.cancelled())
        except Exception:return True
    def _offer(self,key,text,priority,due):
        # Caller holds cv. Retain at most one fresh, highest-priority event.
        if self.closed or not self.enabled or key in self.seen or self.delivered>=self.max_updates:return
        if self.pending and self.pending[0]==key:return
        now=time.monotonic()
        if self.pending and now-self.pending[3]<=MAX_AGE and self.pending[2]>priority:return
        self.pending=(key,text,priority,now,max(due,self.start+self.first_ack))
        self.cv.notify_all()
    def thinking(self):
        if not self.enabled:return
        with self.cv:
            if self.closed:return
            if self.phase!="thinking":
                self.phase="thinking";self.phase_at=time.monotonic()
                self.phase_text="I'm deciding the next step."
            self.cv.notify_all()
    def action(self,name,args,visible=None):
        if not self.enabled:return
        desc=action_description(name,args)
        with self.cv:
            if self.closed:return
            now=time.monotonic()
            self.phase="tool";self.phase_at=now
            self.phase_text=desc[2] if desc else "I'm waiting for the current operation."
            if desc:
                key,line,_=desc
                # Do not narrate every short read. Actual result transitions
                # are more useful than repeated plans.
                if self.delivered==0 or name not in ("read_file","list_files","find_apps"):
                    line=public_plan(name,visible) or line
                    self._offer("plan:"+key,line,1,now+self.grace)
            self.cv.notify_all()
    def observe(self,name,args,result,receipt,*,uncertain=False):
        if not self.enabled:return
        with self.cv:
            if self.closed:return
            now=time.monotonic()
            self.receipts+=1
            self.phase="thinking";self.phase_at=now;self.phase_text="I'm deciding the next step."
            if uncertain:
                self.fact="The last operation's outcome is uncertain."
                self.pending=None
                return
            item=milestone(name,args,result,receipt)
            if item:
                key,line,priority=item
                self.fact=line
                self._offer("fact:"+key,line,priority,now+self.grace)
            self.cv.notify_all()
    def status(self):
        with self.cv:
            if self.closed or not self.enabled:return None
            return {"phase":self.phase,"elapsed_s":round(time.monotonic()-self.start,2),
                    "observed_operations":self.receipts,"updates":self.delivered,
                    "first_update_ms":self.first_ms,
                    "text":(" ".join((self.fact,self.phase_text)) if self.fact else self.phase_text)}
    def snapshot(self):
        with self.cv:
            return {"updates":self.delivered,"first_update_ms":self.first_ms,
                    "observed_operations":self.receipts}
    def _run(self):
        while True:
            candidate=None
            with self.cv:
                if self.closed or self.delivered>=self.max_updates:return
                now=time.monotonic()
                if self.pending and now-self.pending[3]>MAX_AGE:self.pending=None
                # One honest stalled-phase notice at most; never a looping
                # "checking/working" heartbeat. A new receipt wins over it.
                if (not self.pending and not self.stall_used and self.phase=="tool"
                        and now-self.phase_at>=self.stall_after):
                    self.stall_used=True
                    # Only an actual in-flight operation merits a wait notice.
                    self._offer("stall",self.phase_text,0,now)
                if self.pending:
                    key,text,priority,offered,due=self.pending
                    ready=max(due,self.last+self.min_gap if self.last is not None else self.start+self.first_ack)
                    if now>=ready:
                        self.pending=None;self.seen.add(key);candidate=(key,text)
                        self.last=now;self.delivered+=1
                        if self.first_ms is None:self.first_ms=round((now-self.start)*1000,1)
                if candidate is None:
                    self.cv.wait(.1)
                    continue
            if self._is_cancelled():self.close();return
            # No lock across callback (TTS/UI can be slow). The turn-owned
            # speech queue independently rejects late progress and cancellation.
            with self.cv:
                if self.closed:return
            try:self.notify(candidate[1])
            except Exception:pass

def active_status(persona,text):
    if not status_request(text):return None
    with _LOCK:items=[x for x in _ACTIVE if x.persona==persona]
    if len(items)!=1:return None
    item=items[0]
    if item._is_cancelled():return None
    return item.status()
