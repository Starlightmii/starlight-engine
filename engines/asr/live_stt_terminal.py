#!/usr/bin/env python3
"""
Starlight Live STT Terminal — Parakeet-Unified EN 0.6B GPU fp16 via WS :8765
===========================================================================
Live transcription terminal. Mic → WS :8765 (parakeet-asr.service, GPU fp16
1.3GB) → real-time transcription display with:

  - Live "rolling" partial line (cyan) — updates in place, not stacked
  - Per-partial timestamp + delta-since-utterance-start, ms resolution
  - Real-time audio-level VU meter (RMS computed in capture thread)
  - Latency sparkline of last 60 partials (ms vs utt-start, 0..2s scale)
  - Final transcripts (green) with per-utt stats (yellow)
  - Session stats panel: utts, words, tail latency, RTF, words/sec, p50/p95 ms
  - Error log panel (red)

Keys:  q quit · c clear · s stats · e errors · g graph · p pause mic
"""
import asyncio
import curses
import json
import os
import queue
import subprocess
import sys
import threading
import time
from collections import deque

import numpy as np
import websockets

WS_HOST, WS_PORT = "127.0.0.1", 8765
ADMIN = "http://127.0.0.1:8766"
SAMPLE_RATE = 16000
CHUNK_BYTES = 3200
ALSA_DEV = "pipewire"  # PipeWire ALSA plugin — shares mic with capture_daemon;
                      # raw sysdefault:CARD=PCH fails busy while the daemon holds it
SPARK_W = 50
SPARK_H = 4


def shell(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=4).stdout.strip()
    except Exception:
        return "?"


def gpu_line():
    out = shell(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,power.draw",
                 "--format=csv,noheader,nounits"])
    if not out or out == "?":
        return "GPU n/a"
    try:
        util, mem, pwr = [x.strip() for x in out.split(",")]
        return f"GPU {util}% · {mem}MiB · {pwr}W"
    except Exception:
        return out


class MicCapture(threading.Thread):
    def __init__(self, out_q, errors, level_q):
        super().__init__(daemon=True)
        self.q = out_q
        self.errors = errors
        self.level_q = level_q
        self.paused = False

    def run(self):
        cmd = ["arecord", "-D", ALSA_DEV, "-f", "S16_LE", "-r", str(SAMPLE_RATE),
               "-c", "1", "-t", "raw", "-q"]
        while True:
            proc = None
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL,
                                        bufsize=CHUNK_BYTES * 8)
                while True:
                    data = proc.stdout.read(CHUNK_BYTES)
                    if not data:
                        raise RuntimeError("arecord EOF")
                    if not self.paused:
                        arr = np.frombuffer(data, dtype=np.int16)
                        if arr.size:
                            rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2)))
                            try:
                                self.level_q.put_nowait(rms)
                            except queue.Full:
                                pass
                        try:
                            self.q.put_nowait((time.monotonic(), data))
                        except queue.Full:
                            pass
            except Exception as e:
                self.errors.append(f"capture: {e}")
                if proc:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                time.sleep(1.0)


class ASRClient(threading.Thread):
    def __init__(self, audio_q, events, errors):
        super().__init__(daemon=True)
        self.audio_q = audio_q
        self.events = events
        self.errors = errors
        self.loop = None

    def run(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._main())
        finally:
            self.loop.close()

    async def _main(self):
        uri = f"ws://{WS_HOST}:{WS_PORT}/ws"
        backoff = 1.0
        while True:
            try:
                async with websockets.connect(uri, ping_interval=20, ping_timeout=20,
                                              max_queue=128) as ws:
                    self.events.append(("conn", f"connected {uri}", {}))
                    backoff = 1.0
                    await self._session(ws)
            except Exception as e:
                self.errors.append(f"ws: {e}")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 1.5, 8.0)

    async def _session(self, ws):
        recv_q = asyncio.Queue()
        receive_stop = asyncio.Event()

        async def receiver():
            try:
                while not receive_stop.is_set():
                    msg = await ws.recv()
                    try:
                        data = json.loads(msg)
                    except Exception:
                        continue
                    if "partial" in data:
                        recv_q.put_nowait(("partial", data["partial"]))
                    elif "final" in data:
                        recv_q.put_nowait(("final", data["final"]))
            except Exception as e:
                self.errors.append(f"ws recv: {e}")

        rcv_task = asyncio.create_task(receiver())
        try:
            last_send = 0.0
            while True:
                # drain incoming events
                while True:
                    try:
                        kind, text = recv_q.get_nowait()
                        self.events.append((kind, text, {"ts_recv": time.monotonic()}))
                    except asyncio.QueueEmpty:
                        break

                # send audio: limit to ~real-time pace (one chunk per ~100ms)
                now = asyncio.get_event_loop().time()
                if now - last_send >= 0.1:
                    try:
                        ts, pcm = self.audio_q.get_nowait()
                    except queue.Empty:
                        await asyncio.sleep(0.01)
                        continue
                    await ws.send(pcm)
                    last_send = now
                else:
                    # yield to the event loop so pings + recv can fire
                    await asyncio.sleep(0.02)
        finally:
            receive_stop.set()
            rcv_task.cancel()
            try:
                await rcv_task
            except Exception:
                pass


def vu_bar(rms, lo=0.0, hi=28000.0, width=24):
    rms = max(lo, min(hi, rms))
    norm = (rms - lo) / (hi - lo) if hi > lo else 0.0
    n_full = int(round(norm * width))
    n_full = max(0, min(width, n_full))
    chars = "▁▂▃▄▅▆▇█"
    return chars[n_full - 1] * n_full + "·" * (width - n_full) if n_full else "·" * width


def draw_sparkline(scr, y, W, history):
    data = list(history)[-SPARK_W:]
    if len(data) < 2:
        return y
    cap = 2000.0
    pts = [min(p, cap) / cap for p in data]
    try:
        scr.addstr(y, 1, f" partial-latency sparkline (last {len(data)} partials · scale 0-2.0s · ←older newer→) ",
                   curses.A_DIM | curses.A_BOLD)
    except curses.error:
        return y + 1
    y += 1
    for row_i in range(SPARK_H):
        threshold = (SPARK_H - row_i) / SPARK_H
        line = "".join("█" if v >= threshold else " " for v in pts)
        try:
            scr.addstr(y, 1, f"{((SPARK_H-row_i)/SPARK_H*2):.1f}s│", curses.color_pair(3))
            scr.addstr(y, 7, line.ljust(W - 10), curses.color_pair(6) | curses.A_BOLD)
        except curses.error:
            pass
        y += 1
    return y


def draw_vu(scr, y, W, rms):
    bar = vu_bar(rms, 0.0, 28000.0, 24)
    try:
        scr.addstr(y, 1, " MIC  ", curses.color_pair(5) | curses.A_BOLD)
        scr.addstr(y, 7, "│" + bar + "│", curses.color_pair(3))
        rms_x = min(W - 12, 7 + len(bar) + 3)
        scr.addstr(y, rms_x, f"rms {rms:6.0f}", curses.color_pair(3))
    except curses.error:
        pass
    return y + 1


def main(scr):
    curses.curs_set(0)
    scr.nodelay(True)
    scr.timeout(60)
    curses.start_color()
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_GREEN, -1)
    curses.init_pair(2, curses.COLOR_CYAN, -1)
    curses.init_pair(3, curses.COLOR_YELLOW, -1)
    curses.init_pair(4, curses.COLOR_RED, -1)
    curses.init_pair(5, curses.COLOR_MAGENTA, -1)
    curses.init_pair(6, curses.COLOR_WHITE, -1)

    errors = deque(maxlen=40)
    audio_q = queue.Queue(maxsize=64)
    level_q = queue.Queue(maxsize=4)
    events = deque()
    finals = []
    partials_history = deque(maxlen=SPARK_W)

    mic = MicCapture(audio_q, errors, level_q)
    mic.start()
    asr = ASRClient(audio_q, events, errors)
    asr.start()

    current_partial = ""
    n_partials_in_utt = 0
    utt_start_ts = None
    last_partial_change_ts = None
    last_vu_rms = 0.0
    show_stats = True
    show_errors = True
    show_graph = True
    paused = False
    connected_seen = False
    last_render = 0.0
    t_start = time.monotonic()

    scr.erase()
    while True:
        ch = scr.getch()
        if ch in (ord('q'), ord('Q'), 27):
            break
        if ch == ord('c'):
            finals.clear()
            partials_history.clear()
            current_partial = ""
            n_partials_in_utt = 0
            utt_start_ts = None
            last_partial_change_ts = None
        if ch == ord('s'):
            show_stats = not show_stats
        if ch == ord('e'):
            show_errors = not show_errors
        if ch == ord('g'):
            show_graph = not show_graph
        if ch == ord('m'):
            paused = not paused
            mic.paused = paused

        try:
            while True:
                last_vu_rms = level_q.get_nowait()
        except queue.Empty:
            pass

        got_event = False
        while True:
            try:
                kind, text, meta = events.popleft()
            except IndexError:
                break
            got_event = True
            now = meta.get("ts_recv", time.monotonic())
            if kind == "conn":
                connected_seen = True
            elif kind == "partial":
                if text != current_partial:
                    if utt_start_ts is None:
                        utt_start_ts = now
                    current_partial = text
                    n_partials_in_utt += 1
                    last_partial_change_ts = now
                    lat_ms = max(0.0, (now - utt_start_ts) * 1000.0)
                    partials_history.append(lat_ms)
            elif kind == "final":
                tail = (now - utt_start_ts) if utt_start_ts else 0.0
                ntok = len(text.split()) if text else 0
                last_partial_lat = partials_history[-1] if partials_history else 0.0
                finals.append({
                    "text": text, "tail": tail, "words": ntok,
                    "partials": n_partials_in_utt,
                    "last_partial_lat": last_partial_lat,
                })
                current_partial = ""
                n_partials_in_utt = 0
                utt_start_ts = None
                last_partial_change_ts = None

        if not got_event:
            time.sleep(0.005)

        if last_partial_change_ts and (time.monotonic() - last_partial_change_ts) > 3.0:
            current_partial = ""

        now = time.monotonic()
        if now - last_render < 0.062:
            continue
        last_render = now

        scr.erase()
        H, W = scr.getmaxyx()

        # header
        try:
            scr.addstr(0, 0,
                       " STARLIGHT LIVE STT — parakeet-unified 0.6b · gpu fp16 · ws :8765 "[:W-1].ljust(W-1),
                       curses.color_pair(5) | curses.A_BOLD)
        except curses.error:
            pass
        try:
            la = os.getloadavg()[0]
        except Exception:
            la = 0.0
        try:
            scr.addstr(1, 0, f" {gpu_line()} · load {la:.2f} · {CHUNK_BYTES*1000//(SAMPLE_RATE*2)}ms chunks "[:W-1].ljust(W-1),
                       curses.color_pair(3))
        except curses.error:
            pass

        # badges
        bx = 0
        for txt, col in [(("LIVE" if connected_seen else "WAIT"), 5 if connected_seen else 4),
                         ("PAUSED" if paused else None, 4)]:
            if txt is None:
                continue
            try:
                scr.addstr(2, bx, f" {txt} ", curses.color_pair(col) | curses.A_BOLD)
            except curses.error:
                pass
            bx += len(txt) + 3
        y = 3

        # live partial — single in-place line, with word-wrap so long
        # partials don't ghost across renders and don't exceed the column
        if current_partial and utt_start_ts:
            since_utt_ms = (now - utt_start_ts) * 1000
            prefix = f" [t+{since_utt_ms/1000:5.2f}s] ▶ "
            avail = max(1, W - len(prefix) - 1)
            # word-wrap the partial to the available width
            words = current_partial.split()
            lines_to_draw = []
            cur = ""
            for w in words:
                if cur and len(cur) + 1 + len(w) > avail:
                    lines_to_draw.append(cur)
                    cur = w
                elif not cur:
                    cur = w
                else:
                    cur = cur + " " + w
            if cur:
                lines_to_draw.append(cur)
            # draw each line, indented under the prefix on the first line
            for i, line in enumerate(lines_to_draw):
                if y >= H - 1:
                    break
                if i == 0:
                    try:
                        scr.addstr(y, 0, prefix[:W-1].ljust(W-1),
                                   curses.color_pair(2) | curses.A_BOLD)
                        scr.addstr(y, len(prefix), line[:max(0, W - len(prefix) - 1)],
                                   curses.color_pair(2))
                    except curses.error:
                        pass
                else:
                    indent = " " * len(prefix)
                    try:
                        scr.addstr(y, 0, indent[:W-1].ljust(W-1),
                                   curses.color_pair(2) | curses.A_BOLD)
                        scr.addstr(y, len(prefix), line[:max(0, W - len(prefix) - 1)],
                                   curses.color_pair(2))
                    except curses.error:
                        pass
                y += 1
        else:
            y += 1  # spacer when no live partial

        # sparkline
        if show_graph and len(partials_history) >= 2:
            y = draw_sparkline(scr, y, W, partials_history)

        # VU
        y = draw_vu(scr, y, W, last_vu_rms)
        y += 1

        # bottom panels sizing
        err_rows = (min(len(errors), 4) + 2) if show_errors else 0
        stat_rows = 4 if (show_stats and finals) else 0
        avail = H - y - err_rows - stat_rows - 1
        avail = max(avail, 3)
        # how many finals fit (2 lines each)
        n_finals = min(len(finals), avail // 2)

        if n_finals == 0:
            try:
                scr.addstr(y, 1, " — waiting for first utterance…", curses.A_DIM)
            except curses.error:
                pass
            y += 1
        else:
            for f in reversed(finals[-n_finals:]):
                if y + 2 >= H - 1:
                    break
                # word-wrap the final text to a clean paragraph
                ftext = f['text']
                ftext_words = ftext.split()
                # how many lines we can give this final (max avail)
                lines_for_f = min(len(ftext_words), max(1, (H - y - err_rows - stat_rows - 2) // 2))
                lines_for_f = max(1, lines_for_f)
                f_lines = []
                cur = ""
                for w in ftext_words:
                    if cur and len(cur) + 1 + len(w) > W - 4:
                        f_lines.append(cur)
                        cur = w
                    elif not cur:
                        cur = w
                    else:
                        cur = cur + " " + w
                if cur:
                    f_lines.append(cur)
                if not f_lines:
                    f_lines = [""]
                # show first line as the bold final
                try:
                    scr.addstr(y, 1, "» " + f_lines[0][:W-4], curses.color_pair(1) | curses.A_BOLD)
                except curses.error:
                    pass
                y += 1
                # continuation lines
                for cont in f_lines[1:lines_for_f]:
                    if y + 2 >= H - 1:
                        break
                    try:
                        scr.addstr(y, 3, cont[:W-6], curses.color_pair(1))
                    except curses.error:
                        pass
                    y += 1
                # stat line
                rt_marker = " ●" if f['tail'] < 3.0 else ""
                stat_line = (f"   utt #{len(finals)}: {f['words']:>3} words · "
                             f"end→final +{f['tail']:.2f}s{rt_marker} · "
                             f"{f['partials']} partials · "
                             f"last↔firstpartial {f['last_partial_lat']/1000:.2f}s")
                try:
                    scr.addstr(y, 1, stat_line[:W-2], curses.color_pair(3))
                except curses.error:
                    pass
                y += 1

        # stats panel
        if stat_rows:
            sy = H - 1 - err_rows - stat_rows
            try:
                scr.addstr(sy, 0, "─" * (W-1), curses.A_DIM)
            except curses.error:
                pass
            n = len(finals)
            avg_tail = sum(f["tail"] for f in finals) / n
            max_tail = max(f["tail"] for f in finals)
            avg_firstp = sum(f["last_partial_lat"] for f in finals) / n
            tot_w = sum(f["words"] for f in finals)
            tot_p = sum(f["partials"] for f in finals)
            elapsed = time.monotonic() - t_start
            try:
                scr.addstr(sy+1, 1,
                           f"SESSION {n} utts · {tot_w} words · {tot_p} partials · wall {elapsed/60:.1f}m",
                           curses.color_pair(3))
                scr.addstr(sy+2, 1,
                           f"end→final avg {avg_tail:.2f}s · max {max_tail:.2f}s · first-partial avg {avg_firstp/1000:.2f}s",
                           curses.color_pair(3))
                scr.addstr(sy+3, 1,
                           f"words/min {tot_w/max(elapsed/60, 0.01):.1f} · errors {len(errors)} · CPU 0 · GPU fp16",
                           curses.color_pair(3))
                if partials_history:
                    scr.addstr(H-1-err_rows-1, 1,
                               f"partial latencies p50 {np.median(partials_history):.0f}ms · "
                               f"p95 {np.percentile(partials_history,95):.0f}ms · "
                               f"min {min(partials_history):.0f}ms · max {max(partials_history):.0f}ms",
                               curses.color_pair(3))
            except curses.error:
                pass
        elif partials_history:
            sy = H - 1 - err_rows - 1
            try:
                scr.addstr(sy, 1,
                           f"partial latencies p50 {np.median(partials_history):.0f}ms · "
                           f"p95 {np.percentile(partials_history,95):.0f}ms · "
                           f"min {min(partials_history):.0f}ms · max {max(partials_history):.0f}ms",
                           curses.color_pair(3))
            except curses.error:
                pass

        # errors
        if err_rows:
            ey = H - 1 - min(len(errors), 4) - 1
            try:
                scr.addstr(ey, 0, "─" * (W-1), curses.A_DIM)
                for i, err in enumerate(list(errors)[-4:]):
                    scr.addstr(ey+1+i, 1, f"! {err}"[:W-3], curses.color_pair(4))
            except curses.error:
                pass

        # keybar
        try:
            scr.addstr(H-1, 0,
                       " q quit · c clear · s stats · e errors · g graph · p pause "[:W-1],
                       curses.A_DIM)
        except curses.error:
            pass
        scr.refresh()


if __name__ == "__main__":
    try:
        curses.wrapper(main)
    except KeyboardInterrupt:
        pass
