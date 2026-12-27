"""FastAPI service: health/readiness, metrics, file transcription, streaming WS.

See docs/asr (REPO_MAP + handoff §D) for the exact contract. One process owns
the model; all inference goes through the single GPU worker thread.
"""
import asyncio
import contextlib
import json
import logging
import time
from contextlib import asynccontextmanager

import numpy as np
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, PlainTextResponse

from asr_service import protocol as P
from asr_service.audio import AudioError, decode_wav, is_effectively_silent
from asr_service.config import CFG
from asr_service.metrics import Metrics
from asr_service.worker import BusyError, GPUWorker


def _build_engine(cfg, metrics):
    if cfg.engine == "parakeet":
        from asr_service.engine import Engine
        return Engine(cfg, metrics)
    from asr_service.granite_engine import GraniteEngine
    return GraniteEngine(cfg, metrics)

try:  # the systemd unit runs with cwd=engines; dev runs may not
    from voice.loop_lag import LoopLagMonitor
except ImportError:  # pragma: no cover - path fixup for dev checkouts
    import pathlib
    import sys
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
    from voice.loop_lag import LoopLagMonitor

log = logging.getLogger("asr_service.server")

METRICS = Metrics()
ENGINE = _build_engine(CFG, METRICS)
WORKER = GPUWorker(METRICS, CFG.file_queue_max)
ACTIVE_STREAMS = 0
# Loop-lag stall detector: says WHICH process stalled and for HOW long. The
# 1011 keepalive storm needs attribution, not guesses. Stack dump after 5 s.
LOOP_LAG = LoopLagMonitor(name="asr-server", warn_ms=200.0, dump_stack_after_s=5.0)
# Cumulative stream counters (closed + active sessions), reported in /health.
STREAM_TOTALS = {"connections": 0, "rx_frames": 0, "processed_frames": 0, "dropped_frames": 0}


@asynccontextmanager
async def lifespan(app):
    WORKER.start()
    LOOP_LAG.start()
    loop = asyncio.get_running_loop()
    app.state.load_future = loop.run_in_executor(None, _load_engine)
    log.info("service started; model loading in background")
    yield
    await LOOP_LAG.stop()
    WORKER.stop()


def _load_engine():
    try:
        ENGINE.load()
        if ENGINE.status == "ready":
            # P1-4: warm the worker thread's kernel-plan caches before ready
            # (first stream after load otherwise pays ~250-400 ms per shape).
            ENGINE.status = "worker_warmup"
            try:
                WORKER.submit_stream(ENGINE.thread_warmup).result(timeout=180)
            finally:
                ENGINE.status = "ready"
    except Exception as e:
        ENGINE.status = "error"
        ENGINE.last_error = f"{type(e).__name__}: {e}"
        log.exception("engine load failed")


app = FastAPI(title="Starlight ASR", version="0.1.0", lifespan=lifespan)


# ------------------------------------------------------------------- health

def _decoder_unavailable():
    state = ENGINE.health_state()
    if state == "degraded":
        # One in-process recovery attempt (NeMo: canary; Granite: asset
        # check). Without this, degraded latches forever for CPU errors,
        # whose only recover() call site was the CUDA-error path.
        try:
            ENGINE.recover()
        except Exception:
            pass
        state = ENGINE.health_state()
    if state != "ready":
        return f"engine state: {state}"
    if not WORKER.alive:
        return "ASR decoder worker is not running"
    return None


def _health_body():
    state = ENGINE.health_state()
    worker_alive = WORKER.alive
    worker_down = state == "ready" and not worker_alive
    if worker_down:
        state = "error"
    mode = ENGINE.cuda_graphs_mode
    cuda_graphs = bool(mode and mode not in ("no_graphs", "CudaGraphsMode.NO_GRAPHS"))
    model_name = getattr(ENGINE, "model_name", "parakeet-unified-en-0.6b")
    device_name = getattr(ENGINE, "device", "cuda:0")
    precision = getattr(ENGINE, "precision", "fp16" if CFG.compute_dtype == "float16" else CFG.compute_dtype)
    return {
        "state": state,
        "engine": CFG.engine,
        "model": model_name,
        "device": device_name,
        "precision": precision,
        "default_dtype_ok": bool(ENGINE.default_dtype_ok),
        "model_eval_ok": None if ENGINE.model_eval_ok is None else bool(ENGINE.model_eval_ok),
        "streaming": {"left_s": CFG.left_context_s, "chunk_s": CFG.chunk_s,
                      "right_s": CFG.right_context_s},
        "canary": {"ok": bool(ENGINE.canary.get("ok", False)),
                   "ms": ENGINE.canary.get("ms"),
                   "text": ENGINE.canary.get("actual")},
        "cuda_graphs_decoder": cuda_graphs,
        "cuda_graphs": {**ENGINE.cuda_graphs_info, "active": cuda_graphs},
        "boosting": dict(ENGINE.boosting),
        "vram": ENGINE.vram(),
        "active_streams": ACTIVE_STREAMS,
        "queue_depth": WORKER.queue_depth,
        "worker_alive": worker_alive,
        # reader/decoder accounting: rx > processed means a backlog; dropped > 0
        # means the bounded queue shed old audio to keep the stream live.
        "streams": {**STREAM_TOTALS, "active": ACTIVE_STREAMS},
        "loop_lag": LOOP_LAG.stats.snapshot(),
        "last_error": ("ASR decoder worker is not running" if worker_down else ENGINE.last_error),
    }


@app.get("/health/live")
def health_live():
    return {"status": "alive"}


@app.get("/health")
@app.get("/health/ready")
def health_ready():
    body = _health_body()
    code = 200 if body["state"] == "ready" else 503
    return JSONResponse(body, status_code=code)


@app.get("/metrics")
def metrics():
    return {
        **METRICS.snapshot(),
        "worker": {"queue_depth": WORKER.queue_depth,
                   "file_queue_depth": WORKER.file_queue_depth},
        "engine": {"state": ENGINE.health_state(), "vram": ENGINE.vram(),
                   "cuda_graphs_decoder": ENGINE.cuda_graphs_mode},
    }


# --------------------------------------------------------------- file API

def _err(code, message, status_code, retryable=False, request_id=None):
    return JSONResponse(P.error_obj(code, message, retryable, request_id), status_code=status_code)


def _parse_vocabulary(raw):
    try:
        vocab = json.loads(raw)
    except Exception:
        return None, "x_vocabulary must be a JSON array"
    if not isinstance(vocab, list) or not all(isinstance(v, str) for v in vocab):
        return None, "x_vocabulary must be a JSON array of strings"
    if len(vocab) > CFG.max_vocabulary:
        return None, f"x_vocabulary max {CFG.max_vocabulary} entries"
    if any(len(v) > 40 for v in vocab):
        return None, "x_vocabulary entries max 40 chars"
    return vocab, None


@app.post("/v1/audio/transcriptions")
async def transcriptions(request: Request):
    rid = P.new_id("req")
    t_received = time.perf_counter()
    unavailable = _decoder_unavailable()
    if unavailable:
        return _err("not_ready", unavailable, 503, True, rid)
    try:
        form = await request.form()
    except Exception as e:
        return _err("invalid_audio", f"malformed multipart body: {e}", 400, False, rid)

    for unsupported in ("stream", "timestamp_granularities", "prompt"):
        if unsupported in form:
            return _err("unsupported_parameter", f"{unsupported} is not supported", 400, False, rid)

    model = form.get("model")
    active_model = getattr(ENGINE, "model_name", "parakeet-unified-en-0.6b")
    if model not in (None, active_model, "parakeet-unified-en-0.6b", "granite-speech-5.0-470m-turboctc-Q4_K_M"):
        return _err("unsupported_parameter", f"unknown model: {model}", 400, False, rid)
    language = form.get("language")
    if language not in (None, "en"):
        return _err("unsupported_parameter", f"only language=en is supported, got {language}",
                    400, False, rid)
    response_format = form.get("response_format") or "json"
    if response_format not in ("json", "text", "verbose_json"):
        return _err("unsupported_parameter", f"response_format={response_format}", 400, False, rid)

    vocabulary = None
    raw_vocab = form.get("x_vocabulary")
    if raw_vocab is not None:
        vocabulary, msg = _parse_vocabulary(str(raw_vocab))
        if msg:
            return _err("unsupported_parameter", msg, 400, False, rid)

    upload = form.get("file")
    if upload is None or not hasattr(upload, "read"):
        return _err("invalid_audio", "file field is required", 400, False, rid)
    data = await upload.read()
    if len(data) > CFG.max_upload_mib * (1 << 20):
        return _err("too_long", f"file exceeds {CFG.max_upload_mib} MiB", 413, False, rid)
    try:
        mono, duration = await asyncio.to_thread(decode_wav, data)
    except AudioError as e:
        status = 415 if e.code == "unsupported_format" else 400
        return _err(e.code, e.message, status, False, rid)
    if duration > CFG.max_audio_s:
        return _err("too_long", f"audio is {duration:.1f}s, max {CFG.max_audio_s:.0f}s",
                    413, False, rid)
    if duration < 0.1 or await asyncio.to_thread(is_effectively_silent, mono):
        METRICS.inc("empty_finals")
        return _respond_text("", duration, response_format, rid, 0.0, 0.0)

    info = {}

    def job():
        info["started"] = time.perf_counter()
        return ENGINE.transcribe(mono)

    t_submit = time.perf_counter()
    try:
        fut = WORKER.submit_file(job)
    except BusyError:
        METRICS.error("busy")
        return _err("busy", "file queue full", 503, True, rid)
    try:
        text, res = await asyncio.wait_for(asyncio.wrap_future(fut), timeout=CFG.file_request_timeout_s)
    except asyncio.TimeoutError:
        METRICS.error("timeout")
        return _err("timeout", f"request exceeded {CFG.file_request_timeout_s:.0f}s", 504, True, rid)
    except Exception as e:
        return _engine_error(e, rid)
    processing = time.perf_counter() - t_submit
    queue_wait = max(0.0, info.get("started", t_submit) - t_submit)
    log.info(json.dumps({"evt": "file_transcribed", "request_id": rid,
                         "duration_s": round(duration, 2), "processing_s": round(processing, 3),
                         "queue_wait_s": round(queue_wait, 3), "chars": len(text)}))
    return _respond_text(text, duration, response_format, rid, processing, queue_wait)


def _engine_error(e, rid):
    log.exception("engine error rid=%s", rid)
    is_cuda = "CUDA" in str(e) or "cuda" in type(e).__name__.lower()
    if not is_cuda:
        try:
            import torch
            is_cuda = isinstance(e, torch.cuda.OutOfMemoryError)
        except Exception:
            pass
    if is_cuda:
        ENGINE.degraded = True
        METRICS.error("cuda_error")
        if ENGINE.recover():
            return _err("cuda_error", "GPU error, engine recovered", 500, True, rid)
        return _err("cuda_error", "GPU error, engine failed recovery", 500, False, rid)
    return _err("cuda_error", f"{type(e).__name__}: {e}", 500, False, rid)


def _respond_text(text, duration, response_format, rid, processing, queue_wait):
    if response_format == "text":
        return PlainTextResponse(text)
    if response_format == "verbose_json":
        return {
            "task": "transcribe",
            "language": "english",
            "duration": round(duration, 2),
            "text": text,
            "x_starlight": {
                "model": getattr(ENGINE, "model_name", "parakeet-unified-en-0.6b"),
                "processing_seconds": round(processing, 3),
                "queue_wait_seconds": round(queue_wait, 3),
                "request_id": rid,
            },
        }
    return {"text": text}


# ---------------------------------------------------------------- WS stream

def _effective_config(vocabulary):
    return {
        "model": getattr(ENGINE, "model_name", "parakeet-unified-en-0.6b"),
        "audio": dict(P.WS_AUDIO),
        "streaming": {"left_s": CFG.left_context_s, "chunk_s": CFG.chunk_s,
                      "right_s": CFG.right_context_s},
        "finalizer": CFG.finalizer,
        "local_agreement": CFG.local_agreement,
        "vocabulary": list(vocabulary or CFG.default_vocabulary),
    }


@app.websocket("/v1/asr/stream")
async def ws_stream(ws: WebSocket):
    await ws.accept()
    global ACTIVE_STREAMS
    ACTIVE_STREAMS += 1
    session_id = P.new_id("ses")
    log.info(json.dumps({"evt": "ws_open", "session_id": session_id}))
    try:
        await _ws_session(ws, session_id)
    except WebSocketDisconnect:
        log.info(json.dumps({"evt": "ws_disconnect", "session_id": session_id}))
    except Exception as e:
        log.exception("ws session error session_id=%s", session_id)
        with contextlib.suppress(Exception):
            await _send(ws, session_id, P.session_closed_event("server_error"))
        # Crashed decoder: close with 1011 (internal error) and a REASON, so
        # the client records WHO failed and WHY instead of a bare 1000/1011.
        with contextlib.suppress(Exception):
            await ws.close(code=1011,
                           reason=f"asr session error: {type(e).__name__}"[:120])
    finally:
        ACTIVE_STREAMS -= 1
        with contextlib.suppress(Exception):
            await ws.close()
        log.info(json.dumps({"evt": "ws_cleanup_done", "session_id": session_id}))


async def _send(ws, session_id, event):
    await ws.send_json({**event, "session_id": session_id})


class _Utterance:
    __slots__ = ("id", "st", "start_session_samples", "t_open", "t_first_audio",
                 "first_partial_sent", "first_partial_ms", "seq", "prev_committed",
                 "prev_provisional", "backlog_reported", "onset_mono",
                 "t_first_partial_sent", "t_first_committed", "agreement")

    def __init__(self, st, start_session_samples, t_open):
        self.st = st
        self.id = st.utt_id
        self.start_session_samples = start_session_samples
        self.t_open = t_open
        self.t_first_audio = None
        self.first_partial_sent = False
        self.first_partial_ms = None
        self.seq = 0
        self.prev_committed = ""
        self.prev_provisional = ""
        self.backlog_reported = False
        self.onset_mono = None
        self.t_first_partial_sent = None
        self.t_first_committed = None
        # LocalAgreement-2 keeps the previous hypothesis per utterance so a
        # token is only committed once two consecutive decodes agree on it.
        self.agreement = P.LocalAgreement(CFG.local_agreement)


class _ConnStats:
    """Per-connection reader/decoder accounting (reference ConnStats shape)."""

    __slots__ = ("rx_frames", "rx_samples", "processed_frames", "processed_samples",
                 "dropped_frames", "dropped_control", "partials_sent", "finals_sent")

    def __init__(self):
        for slot in self.__slots__:
            setattr(self, slot, 0)


def _enqueue(inbound, item, stats):
    if inbound.full():
        # The model is `stream_queue_frames` behind; for live speech fresh
        # audio beats complete audio, so drop the OLDEST item and count it.
        try:
            dropped = inbound.get_nowait()
            if dropped[0] == "pcm":
                stats.dropped_frames += 1
            else:
                stats.dropped_control += 1
                log.warning(json.dumps({"evt": "stream_queue_full_drop",
                                        "kind": dropped[0]}))
        except asyncio.QueueEmpty:
            pass
    inbound.put_nowait(item)


async def _ws_reader(ws, inbound, stats):
    """Receive + enqueue ONLY — no model calls, no sends, no JSON parsing.

    As long as this task keeps iterating, uvicorn keeps servicing ping / pong /
    close frames for the connection. The previous single-loop design awaited
    inference inline: the transport stopped being read mid-decode (the ASGI
    receive queue filled, flow control paused reading), both keepalives
    deadlocked, and a healthy client got "1011 keepalive ping timeout" from a
    server that was merely busy (2026-10-18).
    """
    while True:
        try:
            msg = await ws.receive()
        except Exception:
            _enqueue(inbound, ("disconnect", None, time.monotonic()), stats)
            return
        now = time.monotonic()
        if msg.get("type") == "websocket.disconnect":
            _enqueue(inbound, ("disconnect", None, now), stats)
            return
        if msg.get("bytes") is not None:
            raw = msg["bytes"]
            stats.rx_frames += 1
            stats.rx_samples += len(raw) // 2
            _enqueue(inbound, ("pcm", raw, now), stats)
        elif msg.get("text") is not None:
            _enqueue(inbound, ("text", msg["text"], now), stats)


async def _ws_session(ws, session_id):
    if ACTIVE_STREAMS > CFG.max_streams:
        await _send(ws, session_id, P.error_event("busy",
                    f"max {CFG.max_streams} concurrent stream(s)", True))
        await _send(ws, session_id, P.session_closed_event("server_error"))
        return
    unavailable = _decoder_unavailable()
    if unavailable:
        await _send(ws, session_id, P.error_event("not_ready", unavailable, True))
        await _send(ws, session_id, P.session_closed_event("server_error"))
        return

    # First frame must be session.start. receive() (not receive_text) so a
    # bytes-first legacy client gets the contract error instead of a
    # KeyError traceback; a disconnect is also a no-op rejection.
    try:
        first = await asyncio.wait_for(ws.receive(), timeout=5.0)
    except asyncio.TimeoutError:
        first = None
    if first is None or first.get("text") is None:
        with contextlib.suppress(Exception):
            await _send(ws, session_id, P.error_event("bad_request",
                        "first message must be session.start", False))
        return
    try:
        first_msg = json.loads(first["text"])
    except ValueError:
        with contextlib.suppress(Exception):
            await _send(ws, session_id, P.error_event("bad_request",
                        "first message must be session.start", False))
        return
    ok, code, msg = P.validate_session_start(first_msg)
    if not ok:
        await _send(ws, session_id, P.error_event(code, msg, False))
        return

    vocabulary = first_msg.get("vocabulary") or list(CFG.default_vocabulary)
    await _send(ws, session_id, P.session_created_event(session_id, _effective_config(vocabulary)))

    inbound: asyncio.Queue = asyncio.Queue(maxsize=CFG.stream_queue_frames)
    stats = _ConnStats()
    STREAM_TOTALS["connections"] += 1
    reader_task = asyncio.create_task(_ws_reader(ws, inbound, stats),
                                      name=f"asr-reader-{session_id}")
    try:
        await _ws_decoder(ws, session_id, inbound, stats, vocabulary)
    finally:
        reader_task.cancel()
        await asyncio.gather(reader_task, return_exceptions=True)
        STREAM_TOTALS["rx_frames"] += stats.rx_frames
        STREAM_TOTALS["processed_frames"] += stats.processed_frames
        STREAM_TOTALS["dropped_frames"] += stats.dropped_frames
        log.info(json.dumps({
            "evt": "ws_stream_stats", "session_id": session_id,
            "rx_frames": stats.rx_frames, "rx_samples": stats.rx_samples,
            "processed_frames": stats.processed_frames,
            "processed_samples": stats.processed_samples,
            "dropped_frames": stats.dropped_frames,
            "dropped_control": stats.dropped_control,
            "partials_sent": stats.partials_sent, "finals_sent": stats.finals_sent,
        }))


async def _ws_decoder(ws, session_id, inbound, stats, vocabulary):
    """Consume inbound items, run inference, send events.

    Audio arriving from the reader is processed in small coalesced batches
    (up to CFG.stream_coalesce_frames already-queued frames per ENGINE.step
    call) so a model that fell behind catches up in fewer, larger calls; the
    first control frame stops coalescing so commit/clear keep their ordering
    relative to the audio that preceded them.
    """
    session_samples = 0
    idle_s = CFG.session_idle_s
    utt = None
    pending_onset = None
    pending_control = None
    last_activity = time.monotonic()
    last_audio = last_activity
    last_ack = 0

    while True:
        if pending_control is not None:
            kind, payload, rx_at = pending_control
            pending_control = None
        else:
            timeout = None
            if utt is not None:
                deadline = min(last_audio + CFG.no_audio_commit_s, utt.t_open + CFG.max_utterance_s)
                timeout = max(0.01, deadline - time.monotonic())
            if timeout is None:
                timeout = max(0.01, last_activity + idle_s - time.monotonic())

            try:
                kind, payload, rx_at = await asyncio.wait_for(inbound.get(), timeout=timeout)
            except asyncio.TimeoutError:
                now = time.monotonic()
                if utt is not None and now >= utt.t_open + CFG.max_utterance_s:
                    utt = await _finish_utterance(ws, session_id, utt, session_samples, "max_duration")
                    stats.finals_sent += 1
                elif utt is not None:
                    utt = await _finish_utterance(ws, session_id, utt, session_samples, "no_audio")
                    stats.finals_sent += 1
                else:
                    await _send(ws, session_id, P.session_closed_event("idle"))
                    log.info(json.dumps({"evt": "ws_idle_close", "session_id": session_id}))
                    return
                continue

        if kind == "disconnect":
            if utt is not None:
                ENGINE.cancel(utt.st)
            log.info(json.dumps({"evt": "ws_disconnect_cleanup", "session_id": session_id}))
            return
        last_activity = rx_at

        if kind == "pcm":
            raw = payload
            if len(raw) == 0 or len(raw) % 2:
                await _send(ws, session_id, P.error_event("invalid_audio",
                            "odd-sized PCM frame", False, utt.id if utt else None))
                continue
            frames = [raw]
            while len(frames) < CFG.stream_coalesce_frames and not inbound.empty():
                nk, npl, nts = inbound.get_nowait()
                if nk != "pcm":
                    pending_control = (nk, npl, nts)
                    break
                if len(npl) == 0 or len(npl) % 2:
                    await _send(ws, session_id, P.error_event("invalid_audio",
                                "odd-sized PCM frame", False, utt.id if utt else None))
                    continue
                frames.append(npl)
            pcm = np.frombuffer(b"".join(frames), dtype=np.int16)
            stats.processed_frames += len(frames)
            stats.processed_samples += pcm.size
            if utt is None:
                st = ENGINE.new_stream(P.new_id("utt"))
                utt = _Utterance(st, session_samples, rx_at)
                utt.t_first_audio = rx_at
                utt.onset_mono = pending_onset
                pending_onset = None
                await _send(ws, session_id, P.utterance_started_event(
                    utt.id, P.audio_ms(utt.start_session_samples)))
            session_samples += pcm.size
            fut = WORKER.submit_stream(ENGINE.step, utt.st, pcm)
            try:
                res = await asyncio.wait_for(asyncio.wrap_future(fut), timeout=30.0)
            except asyncio.TimeoutError:
                METRICS.error("timeout")
                await _send(ws, session_id, P.error_event("timeout", "decoder stalled", True, utt.id))
                continue
            except Exception as e:
                code = "cuda_error"
                METRICS.error(code)
                ENGINE.degraded = True
                await _send(ws, session_id, P.error_event(code, f"{type(e).__name__}", True, utt.id))
                continue
            last_audio = time.monotonic()
            session_audio_end = P.audio_ms(utt.start_session_samples + utt.st.samples_total)
            if res["ran"]:
                committed, provisional = utt.agreement.update(res["text"])
                if committed and utt.t_first_committed is None:
                    utt.t_first_committed = time.monotonic()
                if committed != utt.prev_committed or provisional != utt.prev_provisional:
                    utt.seq += 1
                    await _send(ws, session_id, P.partial_event(
                        utt.id, utt.seq, committed, provisional, session_audio_end))
                    stats.partials_sent += 1
                    if not utt.first_partial_sent:
                        utt.t_first_partial_sent = time.monotonic()
                        from_audio = (utt.t_first_partial_sent - utt.t_first_audio) * 1000
                        if utt.onset_mono is not None:
                            utt.first_partial_ms = (utt.t_first_partial_sent - utt.onset_mono) * 1000
                        else:
                            utt.first_partial_ms = from_audio
                        METRICS.observe("first_partial_ms", utt.first_partial_ms)
                        METRICS.observe("first_partial_from_audio_ms", from_audio)
                        utt.first_partial_sent = True
                    utt.prev_committed, utt.prev_provisional = committed, provisional
            backlog_ms = 0
            if res["ran"]:
                decoded_ms = utt.st.samples_added * 1000 / 16000
                backlog_ms = max(0, utt.st.audio_end_ms - decoded_ms)
            if backlog_ms > CFG.backlog_overflow_s * 1000:
                utt = await _finish_utterance(ws, session_id, utt, session_samples, "backlog")
                stats.finals_sent += 1
                await _send(ws, session_id, P.error_event("backlog_overflow",
                            "finalized with processed audio only", True, None))
            elif backlog_ms > CFG.backlog_warn_s * 1000 and not utt.backlog_reported:
                utt.backlog_reported = True
                await _send(ws, session_id, P.error_event("backlog",
                            f"backlog {backlog_ms/1000:.1f}s", True, utt.id))
            if stats.processed_frames - last_ack >= 10:
                # Reader→client accounting: clients that don't know the type
                # ignore it; the same counters land in /health on close.
                last_ack = stats.processed_frames
                await _send(ws, session_id, P.ack_event(
                    stats.rx_frames, stats.processed_frames, stats.dropped_frames,
                    P.audio_ms(stats.rx_samples)))

        elif kind == "text":
            try:
                tm = json.loads(payload)
            except ValueError:
                await _send(ws, session_id, P.error_event("bad_request", "invalid JSON", False,
                            utt.id if utt else None))
                continue
            if not isinstance(tm, dict):
                await _send(ws, session_id, P.error_event("bad_request", "invalid JSON", False,
                            utt.id if utt else None))
                continue
            ttype = tm.get("type")
            if ttype == "input.onset":
                try:
                    offset_ms = float(tm.get("offset_ms") or 0.0)
                except (TypeError, ValueError):
                    offset_ms = 0.0
                onset_mono = time.monotonic() - max(0.0, offset_ms) / 1000.0
                if utt is not None:
                    utt.onset_mono = onset_mono
                else:
                    pending_onset = onset_mono
            elif ttype == "input.commit":
                if utt is not None:
                    utt = await _finish_utterance(ws, session_id, utt, session_samples, "client")
                    stats.finals_sent += 1
            elif ttype == "input.clear":
                if utt is not None:
                    ENGINE.cancel(utt.st)
                    await _send(ws, session_id, P.utterance_cancelled_event(utt.id))
                    METRICS.inc("cancelled")
                    utt = None
            elif ttype == "session.update":
                ok, code, msg2 = P.validate_session_update(tm)
                if ok:
                    vocabulary = tm.get("vocabulary") or list(CFG.default_vocabulary)
                else:
                    await _send(ws, session_id, P.error_event(code, msg2, False, None))
            elif ttype == "session.close":
                if utt is not None:
                    ENGINE.cancel(utt.st)
                    utt = None
                await _send(ws, session_id, P.session_closed_event("client"))
                log.info(json.dumps({"evt": "ws_client_close", "session_id": session_id}))
                return
            else:
                await _send(ws, session_id, P.error_event("bad_request",
                            f"unknown message type {ttype!r}", False, utt.id if utt else None))


async def _finish_utterance(ws, session_id, utt, session_samples, reason):
    t0 = time.monotonic()
    fut = WORKER.submit_stream(ENGINE.finalize, utt.st)
    try:
        res = await asyncio.wait_for(asyncio.wrap_future(fut), timeout=30.0)
    except Exception as e:
        code = "timeout" if isinstance(e, asyncio.TimeoutError) else "cuda_error"
        METRICS.error(code)
        await _send(ws, session_id, P.error_event(code, f"finalize failed: {type(e).__name__}",
                    True, utt.id))
        return None
    commit_ms = (time.monotonic() - t0) * 1000
    METRICS.inc("streams_total")
    if not res["text"].strip():
        METRICS.inc("empty_finals")

    def rel(t):
        if t is None or utt.t_first_audio is None:
            return None
        return round((t - utt.t_first_audio) * 1000, 1)

    anchor = "onset" if utt.onset_mono is not None else "first_audio"
    timing = {
        "commit_to_final_ms": round(commit_ms, 1),
        "first_partial_ms": round(utt.first_partial_ms, 1) if utt.first_partial_ms is not None else None,
        "first_partial_from_audio_ms": rel(utt.t_first_partial_sent),
        "anchor": anchor,
    }
    await _send(ws, session_id, P.final_event(
        utt.id, res["text"],
        P.audio_ms(utt.start_session_samples),
        P.audio_ms(utt.start_session_samples + utt.st.samples_total),
        timing,
        CFG.finalizer))
    METRICS.observe("post_speech_final_ms", commit_ms)
    if utt.t_first_audio is not None:
        METRICS.observe("audio_to_final_ms", (time.monotonic() - utt.t_first_audio) * 1000)
    log.info(json.dumps({
        "evt": "utterance_final", "session_id": session_id,
        "utterance_id": utt.id, "reason": reason,
        "audio_ms": utt.st.audio_end_ms, "commit_to_final_ms": round(commit_ms, 1),
        "chars": len(res["text"]),
        "anchor": anchor,
        "onset_offset_ms": rel(utt.onset_mono),
        "queue_wait_ms": (round((utt.st.t_first_audio - utt.t_first_audio) * 1000, 2)
                          if utt.st.t_first_audio is not None and utt.t_first_audio is not None else None),
        **ENGINE.utterance_timing(utt.st),
        "t_first_partial_sent_ms": rel(utt.t_first_partial_sent),
        "t_first_committed_ms": rel(utt.t_first_committed),
        "first_partial_from_onset_ms": (
            round((utt.t_first_partial_sent - utt.onset_mono) * 1000, 1)
            if utt.t_first_partial_sent is not None and utt.onset_mono is not None else None),
    }))
    return None
