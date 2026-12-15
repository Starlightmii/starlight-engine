"""Bounded, browser-free download speed sample, running on the assistant's PC."""
from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import statistics
import subprocess

ENDPOINT = "https://speed.cloudflare.com/__down"
SIZES = (2_000_000, 8_000_000)
_INTENT = re.compile(
    r"^\s*(?:(?:hey|please)[ ,]+)*(?:(?:can|could|would) you\s+)?"
    r"(?:(?:test|check|measure|calculate|calcute|run a test (?:for|on))\s+"
    r"(?:(?:my|our|the|this pc's|this computer's|current)\s+){0,3}"
    r"(?:internet|broadband|connection|network)\s+(?:download\s+)?speed"
    r"|(?:what is|what's|tell me)\s+(?:my|our|the)\s+(?:current\s+)?"
    r"(?:internet|broadband|connection)\s+(?:download\s+)?speed)\b", re.I)
_EXCLUSIONS = re.compile(
    r"\b(?:if|hypothetically|pretend|simulate|script|code example|formula|"
    r"megabytes|gigabytes|mbps|gbps|compare|historical|upload)\b", re.I)


def direct_request(text):
    return bool(_INTENT.search(text) and not _EXCLUSIONS.search(text)
                and not re.search(r"\b(?:don't|do not|never)\s+(?:perform|run|measure|check|test)\b", text, re.I))


def parse_stats(text, count):
    """Require HTTP 200, exact byte count, and finite nonzero body time."""
    try:
        status, size, first, total = text.strip().split()
        size, first, total = int(size), float(first), float(total)
    except (TypeError, ValueError):
        return None
    if status != "200" or size != count or not all(math.isfinite(v) for v in (first,total)) or first < 0:
        return None
    body = total - first
    if body < 0.003:
        return None
    return {"bytes":size, "download_mbps":round(8*size/body/1_000_000,2),
            "body_seconds":round(body,6), "https_first_byte_ms":round(first*1000,1)}


def measure(cancelled=None):
    curl=shutil.which("curl")
    if not curl:
        return {"status":"unavailable","error":"Curl is not installed on this PC; nothing was measured."}
    samples=[]
    for count in SIZES:
        if cancelled and cancelled():
            return {"status":"cancelled","error":"Speed check cancelled."}
        try:
            done=subprocess.run([curl,"--disable","--proto","=https","--noproxy","*",
                "--connect-timeout","3","--max-time","8","--max-filesize",str(count),
                "--fail","--silent","--output","/dev/null","--write-out",
                "%{http_code} %{size_download} %{time_starttransfer} %{time_total}",
                "--",f"{ENDPOINT}?bytes={count}"],capture_output=True,text=True,timeout=9,
                env={"LC_ALL":"C","PATH":"/usr/bin:/bin"})
        except (OSError,subprocess.SubprocessError):
            continue
        sample=parse_stats(done.stdout,count) if done.returncode==0 else None
        if sample:
            samples.append(sample)
    if not samples:
        return {"status":"unavailable","error":"Cloudflare did not return a complete timed download. No speed was measured."}
    sample=samples[-1]  # the largest fully completed transfer
    return {"status":"measured","provider":"Cloudflare","bytes":sample["bytes"],
            "bytes_tested":sum(v["bytes"] for v in samples),"samples":samples,
            "download_mbps":sample["download_mbps"],
            "https_first_byte_ms":round(statistics.median(v["https_first_byte_ms"] for v in samples),1),
            "message":f"Download measured about {sample['download_mbps']:.1f} Mbps to Cloudflare "
                      f"using a {sample['bytes']/1_000_000:g} MB timed sample. "
                      "No browser opened. Upload wasn't tested."}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json",action="store_true",help="print structured measurement and samples")
    args=parser.parse_args()
    result=measure()
    print(json.dumps(result,indent=2) if args.json else result.get("message") or result["error"])
    return 0 if result["status"]=="measured" else 1


if __name__=="__main__":
    raise SystemExit(main())
