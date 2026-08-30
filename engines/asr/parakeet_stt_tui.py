#!/usr/bin/env python3
"""
parakeet-stt — live streaming STT terminal for Parakeet-Unified ASR
====================================================================
Clean curses TUI. Mic → ws://127.0.0.1:8765/ws → partials + finals.

Panels:
  TRANSCRIPT  finalized lines (green, timestamped) + live partial (yellow)
  LATENCY     partial cadence · TRUE final latency (silence→text) · stream rate
  ERRORS      mic/ws errors with timestamps (UI never dies)
  STATS       words, utterances, wpm, connects/drops, uptime

Utterance segmentation: adaptive RMS VAD (rolling noise floor — handles high
ambient). ~700ms silence after speech → send {"type":"end"} → final.

Keys:  q quit · c clear · p pause · e export
Run:   python3 parakeet_stt_tui.py
"""
import asyncio, curses, json, os, subprocess, sys, threading, time
from collections import deque
from datetime import datetime

WS_URL = "ws://127.0.0.1:8765/ws"
ADMIN = "http://127.0.0.1:8766/health"
SR = 16000
CHUNK_MS = 100
CHUNK_BYTES = int(SR * 2 * CHUNK_MS / 1000)
SIL_S, SIL_MS = 0.70, 700            # silence → utterance end
MIN_SPEECH_S = 0.30                   # ignore blips < 300ms
EXPORT = os.path.expanduser("~/stt_export.txt")


class S:
    lines = []                         # (t, kind, text): final|sys|err
    errors = deque(maxlen=100)
    partial = ""                        # current live partial
    model = "…"
    conn = "CONNECTING"
    paused = False
    t0 = time.time()
    connects = drops = partials = finals = words = 0
    part_intervals = deque(maxlen=30)   # seconds between partials
    final_lat = deque(maxlen=30)        # silence→final seconds (true e2e)
    audio_s = 0.0                        # audio pushed to server
    last_partial_t: float | None = None
    end_sent_t: float | None = None     # when {"type":"end"} left
    # vad
    floor_rms = 300.0
    speech = False
    speech_s = 0.0
    silence_s = 0.0


def rms(pcm: bytes) -> float:
    import array
    a = array.array("h"); a.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    if not a:
        return 0.0
    m = sum(x * x for x in a) / len(a)
    return m ** 0.5


# ───────────────────────── audio + VAD thread ─────────────────────────
def mic_loop(q: asyncio.Queue, loop):
    """ffmpeg → PCM16 mono 16k; adaptive VAD; push chunks; drive utterance ends."""
    def send(data, is_json=False):
        asyncio.run_coroutine_threadsafe(q.put((data, is_json)), loop).result(timeout=5)

    src = os.environ.get("PULSE_SOURCE", "default")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "pulse", "-i", src, "-f", "s16le", "-ac", "1",
           "-ar", str(SR), "-"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=0)
    except Exception as e:
        S.errors.append((time.time(), f"mic spawn: {e}")); S.conn = "MIC ERROR"; return

    try:
        while True:
            data = proc.stdout.read(CHUNK_BYTES)
            if not data:
                raise RuntimeError("ffmpeg mic stream ended")
            if S.paused:
                continue

            r = rms(data)
            # adaptive noise floor: slow-track the minimum
            if r < S.floor_rms:
                S.floor_rms = max(80.0, 0.9 * S.floor_rms + 0.1 * r)
            else:
                S.floor_rms = 0.995 * S.floor_rms + 0.005 * r
            thr = max(120.0, S.floor_rms * 2.2)
            talking = r > thr

            if talking:
                S.speech = True
                S.speech_s += CHUNK_MS / 1000
                S.silence_s = 0.0
            elif S.speech:
                S.silence_s += CHUNK_MS / 1000

            # utterance end: enough speech, then silence gap → tell server
            if S.speech and S.silence_s >= SIL_S and S.speech_s >= MIN_SPEECH_S:
                S.speech = False; S.speech_s = 0.0; S.silence_s = 0.0
                S.end_sent_t = time.time()
                send(json.dumps({"type": "end"}), is_json=True)
                continue  # skip audio push for this boundary chunk

            send(data)
            S.audio_s += CHUNK_MS / 1000
    except Exception as e:
        S.errors.append((time.time(), f"mic: {e}")); S.conn = "MIC ERROR"


# ───────────────────────── WS loop (background thread) ─────────────────────────
async def ws_loop(q: asyncio.Queue):
    import websockets, urllib.request
    backoff = 1
    while True:
        try:
            S.conn = "CONNECTING"
            async with websockets.connect(WS_URL, ping_interval=15, ping_timeout=15) as ws:
                S.conn = "LIVE"; S.connects += 1; backoff = 1
                try:
                    with urllib.request.urlopen(ADMIN, timeout=2) as r:
                        S.model = json.loads(r.read()).get("model", "?")
                except Exception:
                    pass

                async def sender():
                    while True:
                        data, is_json = await q.get()
                        await ws.send(data if is_json else data)

                st = asyncio.create_task(sender())
                try:
                    async for msg in ws:
                        t = time.time()
                        d = json.loads(msg)
                        if d.get("partial"):
                            if S.last_partial_t is not None:
                                S.part_intervals.append(t - S.last_partial_t)
                            S.last_partial_t = t
                            S.partials += 1
                            S.partial = d["partial"]
                        elif "final" in d:
                            text = (d["final"] or "").strip()
                            S.finals += 1
                            if S.end_sent_t is not None:
                                S.final_lat.append(t - S.end_sent_t)
                                S.end_sent_t = None
                            S.partial = ""
                            if text:
                                S.words += len(text.split())
                                S.lines.append((t, "final", text))
                finally:
                    st.cancel()
        except Exception as e:
            S.conn = "RETRYING"; S.drops += 1
            S.errors.append((time.time(), f"ws: {type(e).__name__}: {str(e)[:70]}"))
            await asyncio.sleep(backoff); backoff = min(30, backoff * 2)


# ───────────────────────── TUI (main thread) ─────────────────────────
def fmt(t): return datetime.fromtimestamp(t).strftime("%H:%M:%S")
def avg(xs): return sum(xs) / len(xs) if xs else 0.0

P_HD, P_OK, P_WR, P_ER, P_ST, P_DM = 1, 2, 3, 4, 5, 6


def draw(scr):
    H, W = scr.getmaxyx()
    scr.erase(); y = 0

    # header
    scr.addstr(0, 0, " PARAKEET LIVE STT ", curses.color_pair(P_HD) | curses.A_BOLD | curses.A_REVERSE)
    cc = P_OK if S.conn == "LIVE" else (P_ER if "ERROR" in S.conn else P_WR)
    scr.addstr(0, 21, f" {S.conn} ", curses.color_pair(cc) | curses.A_REVERSE)
    scr.addstr(0, 34, (S.model or "?")[: W - 35], curses.color_pair(P_ST) | curses.A_DIM)
    scr.hline(1, 0, curses.ACS_HLINE, W)

    # layout
    LAT_H, ERR_H, STA_H = 5, 3, 4
    top = 2
    trans_h = max(3, H - top - LAT_H - ERR_H - STA_H - 2)

    scr.addstr(top, 0, " TRANSCRIPT", curses.color_pair(P_HD) | curses.A_BOLD)
    scr.addstr(top, 12, f"  q quit · c clear · p pause · e export{'  [PAUSED]' if S.paused else ''}",
               curses.color_pair(P_DM) | curses.A_DIM)
    ty = top + 1
    rows = [(f"{fmt(t)}  {txt}", P_OK if k == "final" else P_DM) for t, k, txt in S.lines]
    if S.partial:
        rows.append((f"{fmt(time.time())}  … {S.partial}", P_WR))
    start = max(0, len(rows) - (trans_h - 1))
    for text, col in rows[start:]:
        if ty >= top + trans_h:
            break
        scr.addstr(ty, 1, text[: W - 2], curses.color_pair(col))
        ty += 1
    for _ in range(ty, top + trans_h):
        scr.addstr(ty, 1, " " * (W - 2)); ty += 1

    y = top + trans_h
    # latency
    scr.addstr(y, 0, " LATENCY", curses.color_pair(P_HD) | curses.A_BOLD); y += 1
    cad = avg(S.part_intervals)
    flat = avg(S.final_lat)
    flat_hist = " ".join(f"{v:.2f}" for v in list(S.final_lat)[-6:])
    wall = time.time() - S.t0
    rate = S.audio_s / wall if wall > 1 else 0
    elapsed_min = max(0.008, wall / 60)
    wpm = S.words / elapsed_min
    scr.addstr(y, 1, f"partial cadence {cad*1000:5.0f} ms   finals {S.finals:3d}   stream {rate:4.2f}x rt   audio {S.audio_s:6.1f}s",
               curses.color_pair(P_ST)); y += 1
    scr.addstr(y, 1, f"final latency (silence→text)  avg {flat*1000:5.0f} ms   last {flat_hist}",
               curses.color_pair(P_ST)); y += 1
    scr.addstr(y, 1, f"vad floor {S.floor_rms:5.0f} rms   words {S.words:4d}   wpm {wpm:4.0f}",
               curses.color_pair(P_ST)); y += 1
    for _ in range(y, top + trans_h + LAT_H):
        scr.addstr(y, 1, " " * (W - 2)); y += 1

    # errors
    scr.addstr(y, 0, " ERRORS", curses.color_pair(P_ER) | curses.A_BOLD); y += 1
    if not S.errors:
        scr.addstr(y, 1, "none", curses.color_pair(P_OK) | curses.A_DIM)
    else:
        for t, msg in list(S.errors)[-1:]:
            scr.addstr(y, 1, f"{fmt(t)}  {msg}"[: W - 2], curses.color_pair(P_ER))
    y += 1
    scr.addstr(y, 1, " " * (W - 2)); y += 1

    # stats footer
    scr.addstr(y, 0, " STATS", curses.color_pair(P_HD) | curses.A_BOLD); y += 1
    scr.addstr(y, 1, f"connects {S.connects}  drops {S.drops}  partials {S.partials}  "
                     f"words {S.words}  uptime {int(wall)}s", curses.color_pair(P_ST))
    y += 1
    scr.addstr(y, 1, f"ws {WS_URL}  export → {EXPORT}", curses.color_pair(P_DM) | curses.A_DIM)
    scr.refresh()


def main():
    # background asyncio loop carries the WS client; mic thread feeds it via queue
    loop = asyncio.new_event_loop()
    q: asyncio.Queue = asyncio.Queue(maxsize=64)

    def _run():
        asyncio.set_event_loop(loop)
        loop.run_forever()

    threading.Thread(target=_run, daemon=True).start()

    async def _start():
        threading.Thread(target=lambda: mic_loop(q, loop), daemon=True).start()
        await ws_loop(q)

    asyncio.run_coroutine_threadsafe(_start(), loop)
    time.sleep(0.3)

    scr = curses.initscr()
    curses.curs_set(0); curses.start_color(); curses.use_default_colors()
    curses.init_pair(P_HD, curses.COLOR_CYAN, -1)
    curses.init_pair(P_OK, curses.COLOR_GREEN, -1)
    curses.init_pair(P_WR, curses.COLOR_YELLOW, -1)
    curses.init_pair(P_ER, curses.COLOR_RED, -1)
    curses.init_pair(P_ST, curses.COLOR_MAGENTA, -1)
    curses.init_pair(P_DM, curses.COLOR_WHITE, -1)
    scr.nodelay(True)

    try:
        while True:
            ch = scr.getch()
            if ch in (ord('q'), 27):
                break
            elif ch == ord('c'):
                S.lines.clear(); S.partial = ""; S.words = S.finals = 0
            elif ch == ord('p'):
                S.paused = not S.paused
            elif ch == ord('e'):
                try:
                    with open(EXPORT, "a") as f:
                        f.write(f"\n=== {datetime.now().isoformat()} ===\n")
                        for t, k, txt in S.lines:
                            f.write(f"{fmt(t)}  [{k}]  {txt}\n")
                    S.lines.append((time.time(), "sys", f"exported → {EXPORT}"))
                except Exception as e:
                    S.errors.append((time.time(), f"export: {e}"))
            try:
                draw(scr)
            except curses.error:
                pass
            time.sleep(0.1)
    finally:
        curses.endwin()
    print(f"\nbye — {S.words} words · {S.finals} utterances · export: {EXPORT}")


if __name__ == "__main__":
    main()
