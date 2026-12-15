"""Read-only view models for actual engine task events, shared by F1/F2/header."""
from __future__ import annotations
import time
from rich.text import Text
from .store import STORE
from .kitwidgets import pal

PHASE={"task":"working","planning":"planning","context":"recalling",
       "reasoning":"reasoning","reviewing":"reviewing","generating":"generating",
       "tool":"using tool","answering":"answering","intent":"local action"}
STATUS={"running":("◉","lav"),"completed":("✓","mint"),"error":("✗","rose"),
        "approval":("◇","amber"),"partial":("◐","amber"),"cancelled":("○","muted"),"observed":("·","cyan")}

def view(stats=None,*,stale=None):
    if stats is None:stats=STORE.get("stats")
    if stale is None:stale=STORE.sample_age("stats")>6 or STORE.get("core_up") is False
    data=stats.get("activity") if isinstance(stats,dict) else None
    if not isinstance(data,dict):return None
    data = dict(data)
    saved = STORE.get("providers")
    if isinstance(saved, dict) or STORE.metric("providers_connected").t:
        saved = saved if isinstance(saved, dict) else {}
        configured = saved.get("configured") or saved.get("active") or {}
        target = "local" if saved.get("mode") == "local" else "cloud"
        item = (saved.get("providers") or {}).get(target) or {}
        data.update(provider=configured, configured_provider=configured,
                    provider_stale=STORE.providers_status() != "live",
                    provider_feed=STORE.providers_status(), provider_mode=saved.get("mode"),
                    provider_connection=item.get("last_test"),
                    last_request=saved.get("last_request"), configured_from_providers=True)
    elif isinstance(data.get("configured_provider"), dict):
        data["provider"] = data["configured_provider"]
    if stale:return {**data,"stale":True,"active":[]}
    return data

def active(data=None):
    if data is None:data=view()
    if not data or data.get("stale"):return None
    rows=[r for r in data.get("active",[]) if isinstance(r,dict)]
    return max(rows,key=lambda r:r.get("updated",0),default=None)

def phase_label(row):
    return PHASE.get(row.get("phase"),"working") if row else ""

def elapsed(row,now=None):
    try:return max(0,(time.time() if now is None else now)-float(row["started"]))
    except (KeyError,TypeError,ValueError):return 0.

def render(app,data,lines=5):
    p=pal(app)
    t=Text(no_wrap=True,overflow="ellipsis")
    if data is None:
        t.append("Activity telemetry unavailable · update or connect voice engine",style=p["muted"])
        return t
    row=active(data)
    counts=data.get("counts") or {}
    pending=data.get("pending_approvals")
    stale=data.get("stale",False)
    if stale:t.append("○ STALE · last known activity",style=p["amber"])
    elif data.get("assistant",{}).get("sleeping"):
        state=data["assistant"]
        t.append("☾ SLEEPING · "+("VAD + ASR wake gate" if state.get("wake_listener") else "voice wake unavailable · type wake up"),style=p["lav"])
    elif row:
        t.append("◉ "+str(row.get("persona") or "assistant").upper()+"  ",style=f"bold {p['lav']}")
        t.append(phase_label(row)+" · "+str(row.get("label") or "")[:70],style=p["text"])
        t.append(f"  T+{elapsed(row):.1f}s",style=p["muted"])
    else:
        t.append("◇ READY",style=p["cyan"])
    provider=data.get("provider") or {}
    if not stale and (provider or row):
        source = row if row else provider
        model = source.get("display_model") or source.get("model") or "not reported"
        label = "running" if row else "last confirmed · stale" if data.get("provider_stale") else "next turn"
        t.append("  · "+label+": "+str(model)[:40],style=p["amber"] if not row and data.get("provider_stale") else p["muted"])
    if pending:
        t.append(f"  ◇ {len(pending)} approval"+("s" if len(pending)!=1 else ""),style=f"bold {p['amber']}")
    if lines<=1:return t
    t.append("\n")
    t.append(f"{counts.get('tasks','—')} tasks  ·  {counts.get('tools','—')} tools  ·  {counts.get('completed','—')} done  ·  {counts.get('errors','—')} failed",style=p["muted"])
    if counts.get("partial"):t.append(f"  ·  {counts['partial']} partial",style=p["amber"])
    state=data.get("assistant") or {}
    if state:t.append(f"  ·  {state.get('notes','—')} notes  ·  {state.get('temporary','—')} working",style=p["cyan"])
    if pending:t.append(f"  ·  starlight desktop pending",style=p["amber"])
    desktop = data.get("desktop") or {}
    if desktop.get("enabled") and lines >= 3:
        changes = desktop.get("events") or []
        label = "waiting for Hyprland"
        if desktop.get("connected"):
            label = "live"
            if changes:
                event = changes[-1]
                labels = {"opened": f"opened {event.get('application', '')}",
                          "workspace": f"workspace {event.get('workspace', '')}",
                          "closed": "window closed"}
                label += " · " + labels.get(event.get("kind"), "window changed")
        t.append("\n")
        t.append(f"◈ DESKTOP  {label}", style=p["cyan"] if desktop.get("connected") else p["amber"])
        lines -= 1
    events=[r for r in data.get("recent",[]) if isinstance(r,dict) and (r.get("phase") in ("tool","intent") or r.get("status") in ("error","approval","cancelled","partial") or r.get("phase")=="task" and r.get("status")=="completed")]
    for r in events[-max(0,lines-2):] if lines>2 else []:
        glyph,key=STATUS.get(r.get("status"),("·","muted"))
        t.append("\n")
        try:stamp=time.strftime("%H:%M:%S",time.localtime(float(r.get("at",0))))
        except (TypeError,ValueError,OverflowError):stamp="--:--:--"
        t.append(stamp+"  ",style=p["faint"])
        t.append(glyph+" ",style=p[key])
        who={"moonlight":"Moonlight","zero_two":"Zero Two"}.get(r.get("persona"),"Assistant")
        t.append(who+" · ",style=p["muted"])
        t.append(str(r.get("label") or phase_label(r))[:90],style=p["text"])
        t.append(" · "+str(r.get("status") or "unknown"),style=p[key])
        if isinstance(r.get("ms"),(int,float)):t.append(f"  {r['ms']} ms",style=p["faint"])
    
    return t


def dashboard(app, data, lines):
    """Show the latest recorded outcome even when only two lines fit."""
    if not data or data.get("stale"):
        return render(app, data, lines)
    p = pal(app)
    out = Text(no_wrap=True, overflow="ellipsis")
    task = active(data)
    pending = data.get("pending_approvals") or []
    assistant = data.get("assistant") or {}
    sleeping = assistant.get("sleeping")
    if pending:
        out.append(f"◇ {len(pending)} awaiting approval  ·  F9 review", style="bold "+p["amber"])
    elif sleeping:
        out.append("☾ SLEEPING  ", style="bold " + p["lav"])
        out.append("Voice wake on" if assistant.get("wake_listener") else "Type wake up", style=p["text"])
    elif task:
        out.append("◉ " + phase_label(task) + "  ", style="bold "+p["lav"])
        out.append(f"{elapsed(task):.1f}s  ", style=p["muted"])
        out.append(str(task.get("label") or ""), style=p["text"])
    else:
        out.append("◇ Task history", style=p["muted"])

    recent = [r for r in data.get("recent", []) if isinstance(r, dict)]
    results = []
    seen = set()
    for event in reversed(recent):
        if event.get("phase") not in ("task", "tool", "intent"):
            continue
        status = event.get("status")
        if status not in STATUS or status == "running":
            continue
        ident = event.get("id")
        if ident and event.get("phase") == "task":
            if ident in seen:
                continue
            seen.add(ident)
        results.append(event)
    counts = data.get("counts") or {}
    if not task and not pending and not sleeping:
        for key, label in (("tasks", "tasks"), ("tools", "tools"), ("errors", "failed")):
            if key in counts:
                out.append(f"   {counts[key]} {label}", style=p["muted"])
    if lines >= 4 and assistant and ("notes" in assistant or "temporary" in assistant):
        out.append(f"\n{assistant.get('notes', '—')} notes  ·  {assistant.get('temporary', '—')} working", style=p["muted"])
        lines -= 1
    if not results and not task and not pending and lines > 1:
        out.append("\nNo recent actions", style=p["muted"])
    for event in results[:max(0, lines-1)]:
        status = event["status"]
        glyph, key = STATUS[status]
        try:
            stamp = time.strftime("%H:%M:%S", time.localtime(float(event["at"])))
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            stamp = "—"
        out.append("\n" + stamp + "  ", style=p["muted"])
        out.append(glyph+" ", style="bold "+p[key])
        if event["phase"] != "task":
            out.append(status + "  ", style=p[key])
        out.append(str(event.get("label") or status), style=p[key] if key in ("amber","rose") else p["text"])
        ms = event.get("ms")
        if isinstance(ms, (int, float)):
            out.append(f"   {ms/1000:.1f} s" if ms >= 1000 else f"   {ms:.0f} ms", style=p["muted"])
    return out
