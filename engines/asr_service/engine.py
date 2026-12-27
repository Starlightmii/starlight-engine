"""ASR engine — buffered streaming inference.

Mirrors the version-matched NeMo example (sha 0f378e9d8,
examples/asr/asr_chunked_inference/rnnt/speech_to_text_streaming_infer_rnnt.py):
the streaming preset [left, chunk, right] is applied in encoder frames via
encoder.set_default_att_context_size, audio is fed through
StreamingBatchedAudioBuffer, and label-looping greedy decoding runs per chunk
carrying decoder state across chunks. No web imports here.
"""
import argparse
import gc
import hashlib
import json
import logging
import time
from collections import deque
from pathlib import Path

import numpy as np
import torch
from omegaconf import open_dict
from asr_service.config import effective_boosting_phrases

log = logging.getLogger("asr_service.engine")


def sha256_file(path, chunk=1 << 22):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def normalize_text(text):
    import re
    text = text.lower()
    text = re.sub(r"[^a-z0-9' ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


class StreamState:
    """One utterance: streaming buffer + decoder state + decoded text."""

    def __init__(self, utt_id, buffer, device):
        self.utt_id = utt_id
        self.buffer = buffer
        self.device = device
        self.decoder_state = None
        self.hyps = None
        self.pending = np.zeros(0, dtype=np.float32)
        self.samples_added = 0
        self.samples_total = 0
        self.seq = 0
        self.text = ""
        self.committed = ""
        self.created_mono = time.monotonic()
        self.finalized = False
        self.t_first_audio = None
        self.t_first_chunk_ready = None
        self.t_first_chunk_done = None
        self.t_first_nonblank = None
        self.chunk_log = []
        self.audio_all = []  # retained for the offline finalizer (P1-3 b)

    @property
    def audio_end_ms(self):
        return int(self.samples_total * 1000 / 16000)


class Engine:
    def __init__(self, cfg, metrics=None):
        self.cfg = cfg
        self.metrics = metrics
        self.device = torch.device("cuda")
        self.model = None
        self.decoding_computer = None
        self.status = "init"
        self.last_error = None
        self.load_info = {}
        self.canary = {}
        self.warmup = {}
        self.subsampling = 8
        self.frame_samples = 1280
        self.context_samples = None
        self.cuda_graphs_mode = None
        self.cuda_graphs_info = {"mode": None, "allow_cuda_graphs": None,
                                 "config_use_cuda_graph_decoder": None}
        self.default_dtype_ok = None
        self.model_eval_ok = None
        self.boosting = {"supported": True, "per_session": True, "enabled": False,
                         "active": False, "alpha": float(self.cfg.boosting_alpha),
                         "phrases": 0, "vram_delta_mib": 0.0}
        self.degraded = False
        self._started_mono = time.monotonic()
        self._gc_pauses = deque(maxlen=64)
        self._gc_started = None
        self._gc_hooked = False

    # ------------------------------------------------------------- lifecycle

    def load(self):
        cfg = self.cfg
        if not self._gc_hooked:
            gc.callbacks.append(self._gc_callback)
            self._gc_hooked = True
        self.status = "waiting_vram"
        self._wait_for_vram()
        self.status = "loading"
        t0 = time.perf_counter()
        log.info("loading model %s", cfg.model_path)
        from nemo.collections.asr.models import ASRModel
        dtype = getattr(torch, cfg.compute_dtype)
        from asr_service.nemo_restore import restore_model
        model = restore_model(ASRModel, cfg.model_path)
        model = model.to(device=self.device, dtype=dtype)
        self.model = model
        self._configure()
        self.load_info = {
            "path": cfg.model_path,
            "sha256": sha256_file(cfg.model_path),
            "dtype": cfg.compute_dtype,
            "load_ms": int((time.perf_counter() - t0) * 1000),
            "vram_mib": round(torch.cuda.memory_allocated() / (1 << 20), 1),
        }
        self.status = "warmup"
        self._warmup()
        self.status = "canary"
        self._canary()
        self.default_dtype_ok = torch.get_default_dtype() == torch.float32
        if not self.default_dtype_ok:
            log.error("default dtype tripwire: torch.get_default_dtype()=%s (must be float32)",
                      torch.get_default_dtype())
        self.model_eval_ok = not self.model.training
        if not self.model_eval_ok:
            log.error("eval tripwire at load: model.training=True (must be eval)")
        if not self.canary.get("ok", False):
            self.status = "error"
            self.last_error = f"canary mismatch: {self.canary.get('actual')!r}"
            log.error("canary FAILED expected=%r actual=%r",
                      self.canary.get("expected"), self.canary.get("actual"))
        else:
            self.status = "ready"
        log.info("engine %s (load %d ms, canary %s)",
                 self.status, self.load_info["load_ms"], self.canary.get("ok"))
        return self.status == "ready"

    def _wait_for_vram(self):
        deadline = time.monotonic() + self.cfg.vram_wait_s
        while True:
            free_mib = torch.cuda.mem_get_info()[0] / (1 << 20)
            if free_mib >= self.cfg.min_free_mib:
                return
            if time.monotonic() > deadline:
                raise RuntimeError(
                    f"GPU has {free_mib:.0f} MiB free, need {self.cfg.min_free_mib} MiB "
                    f"after {self.cfg.vram_wait_s}s")
            log.warning("waiting for VRAM: %.0f MiB free, need %d MiB",
                        free_mib, self.cfg.min_free_mib)
            time.sleep(3)

    def _configure(self):
        m = self.model
        m.eval()
        m.freeze()
        m.to(self.device)
        m.preprocessor.featurizer.dither = 0.0
        m.preprocessor.featurizer.pad_to = 0
        torch.set_grad_enabled(False)
        try:
            torch.set_float32_matmul_precision("high")
        except Exception:
            pass

        mcfg = m.cfg
        if getattr(mcfg.encoder, "att_context_style", None) == "chunked_limited_with_rc":
            m.encoder.set_default_att_context_size(
                att_context_size=[self.left_frames, self.chunk_frames, self.right_frames]
            )
        self.subsampling = m.encoder.subsampling_factor
        stride = mcfg.preprocessor.window_stride
        features_per_sec = 1.0 / stride
        self.frame_samples = (
            (int(mcfg.preprocessor.sample_rate * stride) // self.subsampling) * self.subsampling
        ) * self.subsampling
        from nemo.collections.asr.parts.utils.streaming_utils import ContextSize
        self.context_samples = ContextSize(
            left=self.left_frames * self.frame_samples,
            chunk=self.chunk_frames * self.frame_samples,
            right=self.right_frames * self.frame_samples,
        )

        # P2-1 / P2-2: optional decoder rebuild. The checkpoint ships
        # decoding.greedy.use_cuda_graph_decoder=false; boosting defaults off.
        dec_cfg = m.cfg.decoding
        rebuild = bool(hasattr(m, "cur_decoder") and m.cur_decoder != "rnnt")
        if self.cfg.cuda_graph_decoder:
            with open_dict(dec_cfg.greedy):
                dec_cfg.greedy.use_cuda_graph_decoder = True
            rebuild = True
        if self.cfg.boosting_enabled:
            if str(dec_cfg.strategy) != "greedy_batch":
                raise RuntimeError(f"boosting requires greedy_batch, got {dec_cfg.strategy}")
            with open_dict(dec_cfg.greedy):
                dec_cfg.greedy.boosting_tree = {"key_phrases_list": list(effective_boosting_phrases(self.cfg))}
                dec_cfg.greedy.boosting_tree_alpha = float(self.cfg.boosting_alpha)
            rebuild = True
        alloc_before = torch.cuda.memory_allocated()
        if rebuild:
            # EncDecRNNTBPEModel takes (decoding_cfg, verbose); hybrid models
            # take (decoding_cfg, decoder_type, verbose).
            if hasattr(m, "cur_decoder"):
                m.change_decoding_strategy(dec_cfg, decoder_type="rnnt")
            else:
                m.change_decoding_strategy(dec_cfg)

        infer = m.decoding.decoding
        loop_labels = getattr(infer, "loop_labels", None)
        if loop_labels is not True:
            raise RuntimeError(f"decoder must use greedy_batch loop_labels=True, got {loop_labels}")
        self.decoding_computer = infer.decoding_computer
        if self.decoding_computer is None:
            raise RuntimeError("no label-looping decoding computer on model")
        computer = self.decoding_computer
        mode = getattr(computer, "cuda_graphs_mode", None)
        mode_str = getattr(mode, "value", None) or (str(mode) if mode is not None else "no_graphs")
        self.cuda_graphs_mode = mode_str
        self.cuda_graphs_info = {
            "mode": mode_str,
            "allow_cuda_graphs": bool(getattr(computer, "allow_cuda_graphs", False)),
            "config_use_cuda_graph_decoder": bool(
                getattr(m.cfg.decoding.greedy, "use_cuda_graph_decoder", False)),
        }
        fusion_models = list(getattr(computer, "fusion_models", None) or [])
        self.boosting = {
            "supported": True,
            "per_session": True,
            "enabled": bool(self.cfg.boosting_enabled),
            "active": bool(fusion_models),
            "alpha": float(self.cfg.boosting_alpha),
            "phrases": len(effective_boosting_phrases(self.cfg)) if self.cfg.boosting_enabled else 0,
            "vram_delta_mib": round((torch.cuda.memory_allocated() - alloc_before) / (1 << 20), 1)
            if (self.cfg.boosting_enabled or self.cfg.cuda_graph_decoder) else 0.0,
        }
        if self.cfg.boosting_enabled:
            log.info("boosting enabled=%s active=%s phrases=%d alpha=%.2f vram_delta=%.1f MiB",
                     self.boosting["enabled"], self.boosting["active"], self.boosting["phrases"],
                     self.boosting["alpha"], self.boosting["vram_delta_mib"])
        log.info("preset L%.2fs C%.2fs R%.2fs -> frames %s, frame %d samples; cuda_graphs=%s",
                 self.cfg.left_context_s, self.cfg.chunk_s, self.cfg.right_context_s,
                 (self.left_frames, self.chunk_frames, self.right_frames),
                 self.frame_samples, self.cuda_graphs_mode)

    @property
    def features_per_sec(self):
        return 1.0 / self.model.cfg.preprocessor.window_stride

    @property
    def left_frames(self):
        return int(self.cfg.left_context_s * self.features_per_sec / self.subsampling)

    @property
    def chunk_frames(self):
        return int(self.cfg.chunk_s * self.features_per_sec / self.subsampling)

    @property
    def right_frames(self):
        return int(self.cfg.right_context_s * self.features_per_sec / self.subsampling)

    def _new_buffer(self):
        from nemo.collections.asr.parts.utils.streaming_utils import StreamingBatchedAudioBuffer
        return StreamingBatchedAudioBuffer(
            batch_size=1,
            context_samples=self.context_samples,
            dtype=torch.float32,
            device=self.device,
        )

    def _warmup(self):
        seconds = self.cfg.warmup_s
        tones = (np.sin(2 * np.pi * 220 * np.arange(int(seconds * 16000)) / 16000) * 0.1).astype(np.float32)
        t0 = time.perf_counter()
        for _ in range(2):
            st = self.new_stream("warmup")
            self.step(st, tones, record=False)
            self.finalize(st, record=False)
        self.warmup = {"iters": 2, "audio_s": seconds,
                       "ms": int((time.perf_counter() - t0) * 1000)}
        log.info("warmup done in %d ms", self.warmup["ms"])

    def _canary(self):
        from asr_service.audio import decode_wav
        t0 = time.perf_counter()
        wav, _ = decode_wav(self.cfg.canary_wav.read_bytes())
        expected = self.cfg.canary_text.read_text().strip()
        st = self.new_stream("canary")
        self.step(st, wav, record=False)
        self.finalize(st, record=False)
        actual = st.text.strip()
        self.canary = {
            "ok": normalize_text(actual) == normalize_text(expected),
            "expected": expected,
            "actual": actual,
            "ms": int((time.perf_counter() - t0) * 1000),
        }

    # -------------------------------------------------------------- inference

    def new_stream(self, utt_id):
        # Pre-stream eval tripwire: NeMo's transcribe() can leave the model in
        # training mode (dropout active) and streaming decodes then go blank.
        if self.model is not None and self.model.training:
            log.error("eval tripwire: model.training=True before new stream; forcing eval()")
            self.model.eval()
            self.model_eval_ok = False
        return StreamState(utt_id, self._new_buffer(), self.device)

    def step(self, st: StreamState, pcm, record=True):
        """Feed audio; run 0..n chunk decodes. Returns dict(ran, text, compute_ms)."""
        pcm = np.ascontiguousarray(pcm)
        if pcm.dtype == np.int16:
            pcm = pcm.astype(np.float32) / 32768.0
        else:
            pcm = pcm.astype(np.float32, copy=False)
        if st.t_first_audio is None and pcm.size:
            st.t_first_audio = time.monotonic()
        if self.cfg.finalizer == "offline" and pcm.size:
            st.audio_all.append(pcm.copy())
        st.pending = np.concatenate([st.pending, pcm])
        st.samples_total += pcm.size

        ran = False
        compute_ms = 0.0
        first_need = (self.context_samples.chunk + self.context_samples.right)
        with torch.inference_mode():
            while True:
                need = first_need if st.samples_added == 0 else self.context_samples.chunk
                if st.pending.size < need:
                    break
                block, st.pending = st.pending[:need], st.pending[need:]
                st.samples_added += need
                if st.t_first_chunk_ready is None:
                    st.t_first_chunk_ready = time.monotonic()
                left_frames = min(self.left_frames,
                                  (st.samples_added - need) // self.frame_samples)
                t0 = time.perf_counter()
                stats = self._encode_decode(st, block, is_last=False)
                ms = (time.perf_counter() - t0) * 1000
                if st.t_first_chunk_done is None:
                    st.t_first_chunk_done = time.monotonic()
                compute_ms += ms
                ran = True
                if record:
                    if self.metrics:
                        self.metrics.observe("chunk_compute_ms", ms)
                        block_ms = need * 1000 / 16000
                        self.metrics.observe("compute_rtf", ms / block_ms)
                    self._log_chunk(st, need, left_frames, stats, ms)
        if ran:
            st.text = self._decode_text(st)
            if st.t_first_nonblank is None and st.text.strip():
                st.t_first_nonblank = time.monotonic()
        return {"ran": ran, "text": st.text, "compute_ms": compute_ms}

    def _gc_callback(self, phase, info):
        """Record GC pause windows so _log_chunk can attribute spikes to GC."""
        if phase == "start":
            self._gc_started = time.perf_counter()
        elif phase == "stop" and self._gc_started is not None:
            self._gc_pauses.append((self._gc_started, time.perf_counter()))
            self._gc_started = None

    def _log_chunk(self, st, need, left_frames, stats, total_ms):
        if not self.cfg.timing_log or len(st.chunk_log) >= 4096:
            return
        entry = {
            "evt": "chunk",
            "utt": st.utt_id,
            "idx": len(st.chunk_log),
            "chunk_ms": round(need * 1000 / 16000, 1),
            "left_frames": int(left_frames),
            "enc_ms": stats["enc_ms"],
            "dec_ms": stats["dec_ms"],
            "tokens": stats["tokens"],
            "total_ms": round(total_ms, 2),
            "audio_end_ms": st.audio_end_ms,
        }
        last_gc = self._gc_pauses[-1] if self._gc_pauses else None
        if last_gc is not None:
            entry["gc_since_ms"] = round((time.perf_counter() - last_gc[1]) * 1000, 1)
            entry["gc_pause_ms"] = round((last_gc[1] - last_gc[0]) * 1000, 1)
        st.chunk_log.append(entry)
        log.info(json.dumps(entry))

    def thread_warmup(self, seconds=7.5):
        """Full-window streaming pass on the CALLING thread (P1-4 fix).

        Torch/cuDNN/cuBLAS keep per-thread kernel-plan caches. The load-time
        warmup runs on the loader thread, so the GPU-worker thread's first
        real stream otherwise pays ~250-400 ms per new encoder shape (left
        context 0..70 + finalize) — measured as a ~600 ms first_partial
        penalty and p95 ~390 ms on the first utterance after load. Covering
        every shape once here keeps the first user turn at steady latency.
        """
        t0 = time.perf_counter()
        n = int(seconds * 16000)
        audio = np.zeros(n, dtype=np.float32)
        st = self.new_stream("worker-warmup")
        step = 1600
        for i in range(0, n, step):
            self.step(st, audio[i:i + step], record=False)
        self.finalize(st, record=False)
        ms = (time.perf_counter() - t0) * 1000
        if isinstance(self.warmup, dict):
            self.warmup["worker_thread_ms"] = int(ms)
        log.info("worker-thread warmup: %.1fs stream + finalize in %d ms",
                 seconds, int(ms))
        return ms

    def finalize(self, st: StreamState, record=True):
        t0 = time.perf_counter()
        if self.cfg.finalizer == "offline" and st.samples_total > 0:
            text = self._finalize_offline(st)
        else:
            with torch.inference_mode():
                self._encode_decode(st, st.pending, is_last=True)
            st.pending = np.zeros(0, dtype=np.float32)
            text = self._decode_text(st)
        st.finalized = True
        st.text = text
        ms = (time.perf_counter() - t0) * 1000
        if record and self.metrics:
            self.metrics.observe("finalize_ms", ms)
        return {"text": st.text, "finalize_ms": ms, "audio_end_ms": st.audio_end_ms}

    def _finalize_offline(self, st: StreamState):
        """P1-3 (b): full-utterance offline decode via the unified model.

        Restores the model's native [-1,-1,-1] (offline) attention for one
        transcribe pass, then puts the streaming preset back so the next
        stream is unaffected.

        NeMo's model.transcribe() sets .training=True and does not restore it
        (dropout would then corrupt every subsequent streaming decode), so the
        finally block re-asserts eval mode. Verified via /tmp/opencode/
        offline_state_probe.py: without the eval() restore, stream texts after
        an offline decode are blank/garbage while timings stay normal.
        """
        audio = (np.concatenate(st.audio_all) if st.audio_all
                 else np.zeros(0, dtype=np.float32))
        enc = self.model.encoder
        was_training = self.model.training
        try:
            enc.set_default_att_context_size(att_context_size=[-1, -1, -1])
            att_ctx = list(enc.att_context_size)
            log.info("offline transcribe precondition: training=%s att_context_size=%s audio_s=%.2f",
                     self.model.training, att_ctx, audio.size / self.cfg.sample_rate)
            if self.model.training or att_ctx != [-1, -1, -1]:
                log.error("offline transcribe precondition violated: training=%s att_context_size=%s",
                          self.model.training, att_ctx)
            with torch.inference_mode():
                hyps = self.model.transcribe([audio], batch_size=1, verbose=False)
            log.info("offline transcribe poststate: training=%s att_context_size=%s",
                     self.model.training, list(enc.att_context_size))
            return hyps[0].text if hyps else ""
        finally:
            enc.set_default_att_context_size(
                att_context_size=[self.left_frames, self.chunk_frames, self.right_frames])
            if not was_training:
                self.model.eval()

    def _encode_decode(self, st: StreamState, block_np, is_last):
        block = torch.from_numpy(np.ascontiguousarray(block_np, dtype=np.float32))
        block = block.unsqueeze(0).to(self.device)
        lengths = torch.tensor([block.shape[1]], dtype=torch.long, device=self.device)
        is_last_batch_t = torch.tensor([is_last], dtype=torch.bool, device=self.device)

        st.buffer.add_audio_batch_(
            block,
            audio_lengths=lengths,
            is_last_chunk=is_last,
            is_last_chunk_batch=is_last_batch_t,
        )
        t_enc = time.perf_counter()
        encoder_output, encoder_output_len = self.model(
            input_signal=st.buffer.samples,
            input_signal_length=st.buffer.context_size_batch.total(),
        )
        enc_ms = (time.perf_counter() - t_enc) * 1000
        encoder_output = encoder_output.transpose(1, 2)
        encoder_context = st.buffer.context_size.subsample(factor=self.frame_samples)
        encoder_context_batch = st.buffer.context_size_batch.subsample(factor=self.frame_samples)
        encoder_output = encoder_output[:, encoder_context.left:]
        out_len = torch.where(
            is_last_batch_t,
            encoder_output_len - encoder_context_batch.left,
            encoder_context_batch.chunk,
        )
        t_dec = time.perf_counter()
        chunk_hyps, st.decoder_state = self.decoding_computer(
            x=encoder_output,
            out_len=out_len,
            prev_batched_state=st.decoder_state,
            multi_biasing_ids=None,
        )
        dec_ms = (time.perf_counter() - t_dec) * 1000
        tokens = int(chunk_hyps.current_lengths.sum().item())
        if st.hyps is None:
            st.hyps = chunk_hyps
        else:
            st.hyps.merge_(chunk_hyps)
        return {"enc_ms": round(enc_ms, 2), "dec_ms": round(dec_ms, 2), "tokens": tokens}

    def _decode_text(self, st: StreamState):
        if st.hyps is None:
            return ""
        from nemo.collections.asr.parts.utils.rnnt_utils import batched_hyps_to_hypotheses
        (hyp,) = batched_hyps_to_hypotheses(st.hyps, batch_size=1)
        return self.model.tokenizer.ids_to_text(hyp.y_sequence.tolist())

    def transcribe(self, wav_float32_16k, record=True):
        """Full-utterance file decode via the streaming path (flush finalizer)."""
        st = self.new_stream("file")
        self.step(st, wav_float32_16k, record=record)
        res = self.finalize(st, record=record)
        return res["text"], res

    def utterance_timing(self, st: StreamState):
        """Per-utterance breakdown; times are ms relative to engine t_first_audio."""
        base = st.t_first_audio

        def rel(t):
            return round((t - base) * 1000, 1) if (t is not None and base is not None) else None

        def pct(values, q):
            return round(float(np.percentile(values, q)), 2) if values else None

        totals = [c["total_ms"] for c in st.chunk_log]
        encs = [c["enc_ms"] for c in st.chunk_log]
        decs = [c["dec_ms"] for c in st.chunk_log]
        return {
            "t_first_audio_rx_ms": 0.0 if base is not None else None,
            "t_first_chunk_ready_ms": rel(st.t_first_chunk_ready),
            "t_first_chunk_done_ms": rel(st.t_first_chunk_done),
            "t_first_nonblank_ms": rel(st.t_first_nonblank),
            "chunks": len(st.chunk_log),
            "blank_chunks": sum(1 for c in st.chunk_log if c["tokens"] == 0),
            "tokens_total": sum(c["tokens"] for c in st.chunk_log),
            "chunk_total_p50_ms": pct(totals, 50),
            "chunk_total_p95_ms": pct(totals, 95),
            "chunk_enc_p50_ms": pct(encs, 50),
            "chunk_enc_p95_ms": pct(encs, 95),
            "chunk_dec_p50_ms": pct(decs, 50),
            "chunk_dec_p95_ms": pct(decs, 95),
            "max_left_frames": max((c["left_frames"] for c in st.chunk_log), default=None),
        }

    def cancel(self, st):
        st.pending = np.zeros(0, dtype=np.float32)
        st.decoder_state = None
        st.hyps = None
        st.buffer.samples = None
        st.finalized = True

    def recover(self):
        """One in-process recovery attempt after a runtime CUDA error."""
        try:
            torch.cuda.empty_cache()
            self._canary()
            if self.canary.get("ok"):
                self.degraded = False
                self.status = "ready"
                return True
        except Exception as e:
            log.error("recovery failed: %s", e)
        self.status = "error"
        self.degraded = False
        self.last_error = "cuda error; recovery failed"
        return False

    # ----------------------------------------------------------------- status

    def health_state(self):
        return {
            "init": "starting",
            "waiting_vram": "loading",
            "loading": "loading",
            "warmup": "warming",
            "worker_warmup": "warming",
            "canary": "warming",
            "ready": "degraded" if self.degraded else "ready",
            "error": "failed",
        }.get(self.status, "failed")

    def vram(self):
        allocated = torch.cuda.memory_allocated()
        reserved = torch.cuda.memory_reserved()
        try:
            from gpu_telemetry import own_process
            process = own_process()
        except ImportError:
            process = {"process_mib": None, "process_source": "unavailable", "process_age_s": None}
        to_mib = lambda b: round(b / (1 << 20), 1)
        return {
            **process,
            "torch_allocated_mib": to_mib(allocated),
            "torch_reserved_mib": to_mib(reserved),
            # P2-4: exact peak since process start (for ASR_MIN_FREE_MIB).
            "torch_max_reserved_mib": to_mib(torch.cuda.max_memory_reserved()),
            "torch_max_allocated_mib": to_mib(torch.cuda.max_memory_allocated()),
        }

    def status_snapshot(self):
        try:
            free_mib = round(torch.cuda.mem_get_info()[0] / (1 << 20), 1)
        except Exception:
            free_mib = None
        try:
            import triton
            triton_version = triton.__version__
        except Exception:
            triton_version = None
        return {
            "status": self.status,
            "model": {
                **self.load_info,
                "vram_free_mib": free_mib,
                "vram_allocated_mib": round(torch.cuda.memory_allocated() / (1 << 20), 1)
                if torch.cuda.is_initialized() else None,
            },
            "device": {
                "name": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
                "torch": torch.__version__,
                "triton": triton_version,
            },
            "streaming_preset": {
                "left_context_s": self.cfg.left_context_s,
                "chunk_s": self.cfg.chunk_s,
                "right_context_s": self.cfg.right_context_s,
                "encoder_frames": (self.left_frames, self.chunk_frames, self.right_frames),
            },
            "finalizer": self.cfg.finalizer,
            "boosting": dict(self.boosting),
            "cuda_graphs_decoder": self.cuda_graphs_mode,
            "cuda_graphs": dict(self.cuda_graphs_info),
            "canary": self.canary,
            "warmup": self.warmup,
            "last_error": self.last_error,
            "uptime_s": int(time.monotonic() - self._started_mono),
        }


def _selftest(args):
    from asr_service import config as cfgmod
    from asr_service.audio import decode_wav
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = cfgmod.CFG
    eng = Engine(cfg)
    ok = eng.load()
    print(json.dumps(eng.status_snapshot(), indent=2, default=str))
    if not ok:
        raise SystemExit(2)
    wav, dur = decode_wav(Path(args.wav).read_bytes())
    t0 = time.perf_counter()
    text, res = eng.transcribe(wav)
    wall = time.perf_counter() - t0
    print(f"\nselftest wav={args.wav} dur={dur:.2f}s wall={wall:.3f}s")
    print(f"text: {text!r}")
    print(json.dumps(res, indent=2, default=str))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="ASR engine selftest (GPU)")
    p.add_argument("--wav", default=str(Path(__file__).resolve().parent / "assets" / "canary.wav"))
    _selftest(p.parse_args())
