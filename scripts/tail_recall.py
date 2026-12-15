#!/usr/bin/env python3
"""Tail-recall harness: synthesize -> Parakeet transcribe -> compare last 2 words.

PASS if the last 2 normalised words of the input text equal the last 2 normalised
words of the ASR transcript. Each run prepends a spoken nonce ("Take <n>.") so the
server's synth cache misses and every run is an independent sample; the transcript
is truncated at the nonce before comparing. Saves every failing WAV for listening.

Usage: tail_recall.py <outdir> [n_runs]
Env:   TTS_URL (default http://127.0.0.1:9880/synthesize), ASR_WS (ws://127.0.0.1:8765/ws)
"""
from __future__ import annotations

import asyncio
import http.client
import json
import os
import re
import sys
import urllib.parse

import numpy as np
import soundfile as sf
import websockets

TTS_URL = os.environ.get("TTS_URL", "http://127.0.0.1:9880/synthesize")
ASR_WS = os.environ.get("ASR_WS", "ws://127.0.0.1:8765/ws")
VOICE = os.environ.get("TTS_VOICE", "qiqi")
DEFAULT_OUT = os.environ.get("TAILRECALL_DIR", os.path.join("data", "cache", "tailrecall"))

SENTENCES = [
    "Yes, I can help with that.",
    "I counted twelve stars, then seventy-seven more, and still could not sleep.",
    "Real time voice needs both speed and a steady, natural tone, so the engine must keep the cache warm.",
    "She whispered, then laughed quite suddenly, and the room felt warmer for it.",
]

_NONCE = [0]


def norm(text: str) -> list[str]:
    t = text.lower()
    t = re.sub(r"[^a-z0-9\s]", " ", t)
    return [w for w in t.split() if w]


_NUM_WORDS = {
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
    "seventeen", "eighteen", "nineteen", "twenty", "thirty", "forty", "fifty",
}


def drop_nonce(tokens: list[str]) -> list[str]:
    """REMOVE the spoken nonce ('take <n>') wherever Parakeet placed it.

    The nonce is prepended in the request, but Parakeet may render the number as
    a word ('take eight'), so drop 'take' plus a following number token."""
    out: list[str] = []
    i = 0
    while i < len(tokens):
        if tokens[i] == "take":
            i += 1
            if i < len(tokens) and (tokens[i].isdigit() or tokens[i] in _NUM_WORDS):
                i += 1
            continue
        out.append(tokens[i])
        i += 1
    return out


ALLOWED_SCHEMES = ("http", "https")


def _validated_url(url: str) -> str:
    """Return url only if its scheme is http/https (local service only)."""
    parts = urllib.parse.urlparse(url)
    if parts.scheme not in ALLOWED_SCHEMES:
        raise ValueError(f"unsupported URL scheme: {parts.scheme!r}")
    return url


def _post_json(url: str, payload: dict, timeout: int = 300) -> bytes:
    """POST JSON to a validated http(s) URL and return the response body.

    Uses http.client (not urllib.request) so the transport is unambiguous for a
    fixed local service."""
    parts = urllib.parse.urlparse(_validated_url(url))
    conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    host = parts.hostname
    if not host:
        raise ValueError(f"no host in URL: {url!r}")
    conn = conn_cls(host, parts.port, timeout=timeout)
    try:
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        conn.request(
            "POST", path,
            body=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        data = resp.read()
    finally:
        conn.close()
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}: {data[:200]!r}")
    return data


def synth(text: str, path: str) -> bool:
    _NONCE[0] += 1
    # prepend so the ORIGINAL last two words stay at the end of the sentence
    text_n = f"Take {_NONCE[0]}. {text}"
    try:
        data = _post_json(TTS_URL, {"text": text_n, "voice": VOICE, "play": False})
    except Exception as e:
        print(f"    synth error: {type(e).__name__}: {e}", flush=True)
        return False
    try:
        with open(path, "wb") as f:
            f.write(data)
    except OSError as e:
        print(f"    write error: {e}", flush=True)
        return False
    return True


async def transcribe(path: str) -> str:
    audio, sr = sf.read(path, dtype="float32")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if sr != 16000:
        n = max(1, int(len(audio) * 16000 / sr))
        audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio)
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()
    async with websockets.connect(ASR_WS, max_size=None) as ws:
        step = 3200  # 100 ms @16k
        for i in range(0, len(pcm), step):
            await ws.send(pcm[i:i + step])
        await ws.send(json.dumps({"type": "end"}))
        final = ""
        while True:
            msg = await asyncio.wait_for(ws.recv(), timeout=90)
            try:
                d = json.loads(msg)
            except Exception as e:
                print(f"    bad asr frame: {e}", flush=True)
                continue
            if "final" in d:
                final = d["final"]
                break
            if "partial" in d:
                final = d["partial"]
        return final


async def main() -> int:
    outdir = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_OUT
    try:
        runs = int(sys.argv[2]) if len(sys.argv) > 2 else 10
    except ValueError:
        print(f"n_runs must be an integer, got {sys.argv[2]!r}", flush=True)
        return 2
    if runs < 1:
        print("n_runs must be >= 1", flush=True)
        return 2
    try:
        os.makedirs(outdir, exist_ok=True)
    except OSError as e:
        print(f"cannot create outdir {outdir!r}: {e}", flush=True)
        return 2
    total = 0
    passed = 0
    for idx, text in enumerate(SENTENCES, 1):
        want = norm(text)[-2:]
        ok = 0
        for k in range(1, runs + 1):
            wav = os.path.join(outdir, f"s{idx}_r{k}.wav")
            if not synth(text, wav):
                continue
            try:
                got_raw = await transcribe(wav)
            except Exception as e:
                print(f"  s{idx} r{k}: asr error {type(e).__name__}: {e}", flush=True)
                continue
            got = drop_nonce(norm(got_raw))[-2:]
            total += 1
            if got == want:
                ok += 1
                passed += 1
            else:
                fail = os.path.join(outdir, f"FAIL_s{idx}_r{k}.wav")
                os.replace(wav, fail)
                print(f"  FAIL s{idx} r{k}: want={want} got={got} | '{got_raw[-70:]}'", flush=True)
        pct = 100.0 * ok / runs if runs else 0.0
        print(f"sentence {idx}: {ok}/{runs}  ({pct:.0f}%)  '{text[:48]}...'", flush=True)
    overall = 100.0 * passed / total if total else 0.0
    print(f"OVERALL: {passed}/{total} = {overall:.1f}%")
    return 0 if overall >= 95.0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))



