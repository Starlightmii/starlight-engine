#!/usr/bin/env python3
"""Explicit local owner control surface for scoped project repair."""
import argparse,json,os,signal,sys,threading,secrets
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"engines/voice"),str(ROOT/"engines"),str(ROOT)]
from brain import project_session as P,universal as U,task_runtime as T,provider
from brain import project_transactions as TX

DEFAULT_GOAL="Find the failing test, fix the bug, rerun the original tests and show the diff. Preserve other edits."

def emit(value):print(json.dumps(value,ensure_ascii=False,indent=2),flush=True)

def apply(session):
    # Applying a previously verified snapshot does not need model inference.
    class Local:
        name="local";model="verified-project-checkpoint"
    with T.turn(secrets.token_hex(6),"Apply verified selected-project repair","moonlight",session.area/"history"):
        T.bind(Local());op=T.begin("project_apply",{"session_id":session.id})
        try:
            receipt=session.apply();T.finish(op,"completed",receipt);T.complete("completed")
            emit(receipt)
        except Exception:
            T.finish(op,"error" if session.state["state"]=="ready" else "uncertain",{"error":"Application did not complete; inspect checkpoint"})
            T.complete("partial");raise

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    select=parser.add_mutually_exclusive_group(required=True)
    select.add_argument("--project",type=Path)
    select.add_argument("--resume",help="Reopen a staged checkpoint with fresh permissions")
    select.add_argument("--status",help="Read the persisted session status")
    select.add_argument("--preview",help="Print the complete staged checkpoint diff")
    select.add_argument("--list",action="store_true",help="List local project checkpoints")
    select.add_argument("--revoke",help="Irreversibly revoke this session ID")
    select.add_argument("--recover",help="Observe and reconcile a pending checkpoint; no writes replayed")
    select.add_argument("--apply-existing",help="Apply a previously verified staged repair")
    select.add_argument("--undo",help="Explicit undo of a verified applied checkpoint")
    parser.add_argument("--permission",choices=("inspect","edit","run","command"),action="append")
    parser.add_argument("--apply",action="store_true",help="Explicitly authorize up to 16 verified source-file replacements")
    parser.add_argument("--goal")
    parser.add_argument("--persona",choices=("moonlight","zero_two"),default="moonlight")
    args=parser.parse_args()
    os.environ["STARLIGHT_EXPERIMENTAL_PROJECT_AGENT"]="1"
    if args.list or args.preview:
        if args.permission or args.apply or args.goal:parser.error("Checkpoint inspection does not issue a grant")
        if args.list:emit(P.list_sessions())
        else:print(P.preview(args.preview),end="")
        return 0
    for command,fn in ((args.status,P.status),(args.revoke,P.revoke),(args.recover,TX.recover),(args.undo,P.undo)):
        if command:
            if args.permission or args.apply or args.goal:parser.error("Checkpoint control is a separate local operation")
            emit(fn(command));return 0
    if args.apply_existing:
        if not args.apply or not {"inspect","edit","run"}<=set(args.permission or []) or args.goal:
            parser.error("Apply-existing requires --apply and explicit inspect, edit, run permissions")
    elif not args.permission:parser.error("Select explicit permissions")
    effects=set(args.permission)
    if args.apply:effects.add("apply")
    stop=threading.Event();signal.signal(signal.SIGINT,lambda *_:stop.set())
    if args.resume or args.apply_existing:
        session=P.Session.reopen(args.resume or args.apply_existing,effects,cancelled=stop.is_set)
    else:session=P.Session(args.project,effects,cancelled=stop.is_set)
    print("SESSION",session.id,flush=True)
    if args.apply_existing:
        apply(session);return 0
    goal=args.goal or session.state.get("goal") or DEFAULT_GOAL
    answer="".join(U.generate(goal,args.persona,[],session.area/"history",mode="local",project_session=session))
    print(answer,flush=True);meta=U.last_meta()
    if args.apply and meta.get("project_verified") and not stop.is_set():apply(session)
    emit({"session_id":session.id,"state":session.state["state"],"repair_verified":session.verified()})
    return 0 if meta.get("project_verified") and (not args.apply or session.state["state"]=="applied") else 1
if __name__=="__main__":
    try:raise SystemExit(main())
    except (P.Blocked,OSError,ValueError) as exc:
        print("Blocked:",exc,file=sys.stderr);raise SystemExit(1)
