#!/usr/bin/env python3
"""Play an original Orbit 2.9 cue, optionally, without installing anything."""
import argparse
from pathlib import Path
import runpy
import shutil
import subprocess

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("cue",choices=("start","stage","transfer","verify","hold","retry","done","abort"))
    p.add_argument("--volume",type=int,default=35)
    args=p.parse_args()
    if not 0<=args.volume<=100:p.error("volume must be 0–100")
    if args.volume==0:return
    ns=runpy.run_path(str(Path(__file__).with_name("starlight-orbit-demo.py")))
    audio=ns["make_cue"](args.cue,"orbit",args.volume)
    for name,flags in (("pw-play",["-"]),("paplay",[]),("aplay",["-q","-"]),("ffplay",["-nodisp","-autoexit","-loglevel","error","-i","pipe:0"])):
        executable=shutil.which(name)
        if executable:
            try:
                result=subprocess.run([executable,*flags],input=audio,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=3)
                if result.returncode==0:return
            except (OSError,subprocess.TimeoutExpired):pass

if __name__=="__main__":main()
