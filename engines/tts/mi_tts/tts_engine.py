"""
Qiqi TTS Engine — Core wrapper around Standalone GPT-SoVITS TTS pipeline.

This module provides the QiqiTTS class that loads the Qiqi voice model
and exposes simple methods for text-to-speech synthesis.

Folder Structure:
    qiqi_tts/
    ├── src/             <- GPT-SoVITS dependencies
    ├── models/          <- Pretrained models & weights
    ├── ref_audio/       <- Reference voice samples
    ├── output/          <- Generated audio output
    ├── logs/            <- Inference logs
    ├── config.yaml
    ├── tts_engine.py    # This file
    ├── example.py
    └── __init__.py
"""

import os
import io
import time
import logging
import numpy as np  # type: ignore
import soundfile as sf  # type: ignore
import yaml  # type: ignore
import sounddevice as sd  # type: ignore
import torch  # type: ignore
import gc
import threading
import queue
import warnings
from datetime import datetime
from typing import Optional

class UI:
    CYAN = "\033[96m"
    MAGENTA = "\033[95m"
    BLUE = "\033[94m"
    YELLOW = "\033[93m"
    GREEN = "\033[92m"
    RED = "\033[91m"
    DIM = "\033[2m"
    BOLD = "\033[1m"
    RESET = "\033[0m"

class AudioWorker:
    """Background thread to handle audio playback smoothly without interruptions."""
    def __init__(self, samplerate=44100, device_id=None):
        self.queue = queue.Queue()
        self.samplerate = samplerate
        self.device_id = device_id
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._worker_loop, daemon=True)
        self.thread.start()

    def _worker_loop(self):
        # We use a simple OutputStream and manual feeding for better control
        try:
            with sd.OutputStream(
                samplerate=self.samplerate,
                channels=1,
                dtype='float32',
                device=self.device_id,
                blocksize=2048
            ) as stream:
                while not self.stop_event.is_set():
                    try:
                        chunk = self.queue.get(timeout=0.1)
                        if chunk is None: break # Sentinel
                        
                        # Add sub-audible dither to keep driver awake
                        dither = (np.random.rand(len(chunk)) - 0.5) * 0.0001
                        chunk = chunk.astype(np.float32) + dither.astype(np.float32)
                        
                        stream.write(chunk.reshape(-1, 1))
                    except queue.Empty:
                        continue
        except Exception as e:
            print(f"\n{UI.RED}[Audio Worker Error] {e}{UI.RESET}")

    def play(self, chunk):
        self.queue.put(chunk)

    def stop(self):
        self.queue.put(None)
        self.stop_event.set()
        self.thread.join(timeout=1.0)


class QiqiTTS:
    """
    Standalone GPT-SoVITS Text-to-Speech engine with the Qiqi voice model.

    Usage::

        from qiqi_tts import QiqiTTS

        tts = QiqiTTS()                                          # loads models
        tts.synthesize("Hello world!", output_path="output.wav")  # generate audio
        audio_bytes = tts.synthesize_to_bytes("Hello world!")     # get raw bytes
    """

    def __init__(self, config_path: Optional[str] = None):
        """
        Initialize the Qiqi TTS engine.

        Args:
            config_path: Path to the YAML config file. If None, uses the
                         default config.yaml in the qiqi_tts package directory.
        """
        self.logger = logging.getLogger(__name__)
        self._i18n = None  # type: ignore
        self._module_dir = os.path.dirname(os.path.abspath(__file__))

        # Setup organized folders
        self._ref_audio_dir = os.path.join(self._module_dir, "ref_audio")
        self._output_dir = os.path.join(self._module_dir, "output")
        self._logs_dir = os.path.join(self._module_dir, "logs")

        for d in [self._ref_audio_dir, self._output_dir, self._logs_dir]:
            os.makedirs(d, exist_ok=True)

        # Setup logging
        self._setup_logging()

        # Load config
        if config_path is None:
            config_path = os.path.join(self._module_dir, "config.yaml")

        with open(config_path, "r", encoding="utf-8") as f:
            self._config = yaml.safe_load(f)

        # Ensure 'defaults' is always a dict (yaml.safe_load may give None for 'defaults: null')
        if not self._config.get("defaults"):
            self._config["defaults"] = {}

        # Resolve relative paths to absolute based purely on THIS directory
        self._resolve_paths()

        # Validate reference audio exists
        ref_path = self._config.get("ref_audio_path", "")
        if not os.path.exists(ref_path):
            self.logger.warning(f"Reference audio not found: {ref_path}")
            print(f"⚠ Warning: Reference audio not found at {ref_path}")
        else:
            self.logger.info(f"Reference audio: {ref_path}")

        # Build TTS pipeline
        self._pipeline = None
        self._setup_pipeline()

        self.logger.info("Qiqi TTS Engine initialized successfully")
        print(f"\n{'='*60}")
        print(f"  Qiqi TTS Self-Contained Engine ready!")
        print(f"  Device      : {self._config['device']}")
        print(f"  Version     : {self._config['version']}")
        print(f"  Ref Audio   : {os.path.basename(ref_path)}")
        print(f"  Output Dir  : {self._output_dir}")
        print(f"{'='*60}\n")

    def _setup_logging(self):
        """Configure logging to file in the logs/ directory."""
        log_file = os.path.join(
            self._logs_dir,
            f"qiqi_tts_{datetime.now().strftime('%Y%m%d')}.log"
        )
        self.logger = logging.getLogger("QiqiTTS")
        self.logger.setLevel(logging.INFO)

        if not self.logger.handlers:
            fh = logging.FileHandler(log_file, encoding="utf-8")
            fh.setFormatter(logging.Formatter(
                "%(asctime)s | %(levelname)-7s | %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S"
            ))
            self.logger.addHandler(fh)

    def _resolve_paths(self):
        """Convert relative paths in config to absolute paths within this module."""
        mod_dir = self._module_dir

        # Model paths (relative to qiqi_tts/ directory)
        for key in ["gpt_weights_path", "sovits_weights_path", "bert_base_path", "cnhuhbert_base_path", "sv_base_path"]:
            path = self._config.get(key, "")
            if path and not os.path.isabs(path):
                self._config[key] = os.path.join(mod_dir, path)

        # Reference audio path
        ref_path = self._config.get("ref_audio_path", "")
        if ref_path and not os.path.isabs(ref_path):
            self._config["ref_audio_path"] = os.path.normpath(os.path.join(mod_dir, ref_path))

    def _setup_pipeline(self):
        """Initialize the TTS pipeline from the local src/ folder."""
        # __init__.py has already added our local src/ to sys.path
        import sys
        if self._module_dir not in sys.path:
            sys.path.insert(0, self._module_dir)

        from TTS_infer_pack.TTS import TTS, TTS_Config  # type: ignore
        from tools.i18n.i18n import I18nAuto  # type: ignore
        import TTS_infer_pack.text_segmentation_method as splitter  # type: ignore

        self._i18n = I18nAuto()
        # So this imports from qiqi_tts/src/TTS_infer_pack/TTS.py
        try:
            # The imports above are now outside the try block as per the user's snippet.
            # This block now only contains the 'from sv import SV' import.
            from sv import SV  # type: ignore
        except ImportError as e:
            print(f"Error: Failed to import from local src/: {e}")
            print("Did you run build_standalone.py?")
            raise

        # ── Smart is_half selection ─────────────────────────────────
        # Default to fp32 on GPU because GPT-SoVITS has KNOWN dtype-mismatch
        # bugs in fp16 mode (BERT and SV sub-models don't share the same
        # autocast policy and "Input type (torch.cuda.FloatTensor) and
        # weight type (torch.cuda.HalfTensor) should be the same" errors
        # are not recoverable at runtime). The user can opt back into fp16
        # via MOONLIGHT_FORCE_FP16=1 or via the wizard.
        requested_half = bool(self._config.get("is_half", True))
        force_fp16 = os.environ.get("MOONLIGHT_FORCE_FP16", "0") == "1"
        force_fp32 = os.environ.get("MOONLIGHT_FORCE_FP32", "1") != "0"  # default ON

        if force_fp16:
            # Explicit FP16 override — skip safety checks
            resolved_half = True
        elif force_fp32:
            resolved_half = False
        else:
            resolved_half = self._resolve_is_half(requested_half) and bool(requested_half)

        self._config["is_half"] = resolved_half

        # Persist the choice to config.yaml so subsequent runs don't need
        # to re-decide.
        try:
            cfg_path = os.path.join(self._module_dir, "config.yaml")
            with open(cfg_path, "r", encoding="utf-8") as f:
                persisted = yaml.safe_load(f) or {}
            if not force_fp16:
                persisted["is_half"] = bool(resolved_half)
            with open(cfg_path, "w", encoding="utf-8") as f:
                yaml.safe_dump(persisted, f, default_flow_style=False, sort_keys=False)
        except OSError:
            pass

        if resolved_half:
            print("  [TTS] Using fp16 (fastest, may raise dtype-mismatch on some GPUs)")
        else:
            print("  [TTS] Using fp32 (safe — no dtype-mismatch errors, ~1.5 GB more VRAM)")

        tts_config = TTS_Config(self._build_tts_config_dict())
        tts_config.device = self._config["device"]
        tts_config.is_half = self._config.get("is_half", True)
        tts_config.t2s_weights_path = self._config["gpt_weights_path"]
        tts_config.vits_weights_path = self._config["sovits_weights_path"]
        tts_config.bert_base_path = self._config["bert_base_path"]
        tts_config.cnhuhbert_base_path = self._config["cnhuhbert_base_path"]

        # Monkeypatch the SV model path BEFORE Pipeline init because v2Pro needs it
        # sv_path is hardcoded in GPT_SoVITS/sv.py, we have to override it to our models/ folder
        import sv as sv_module  # type: ignore
        if hasattr(sv_module, "sv_path"):
            sv_module.sv_path = os.path.join(self._config.get("sv_base_path", ""), "pretrained_eres2netv2w24s4ep4.ckpt")

        # Also monkeypatch the root BigVGAN path just in case
        import TTS_infer_pack.TTS as TTS_module  # type: ignore
        # The true "root" for the copied code is the parent of src/
        TTS_module.now_dir = os.path.join(self._module_dir, "src")

        self.logger.info("Loading Qiqi TTS models...")
        print("Loading Qiqi TTS models... (this may take a moment)")
        self._pipeline = TTS(tts_config)

        # ── Belt-and-braces fp32 guard ────────────────────────────
        # The HuBERT model on disk is saved in fp16; even when
        # tts_config.is_half = False, TTS's init_cnhuhbert_weights
        # SKIPS the .float() cast (because it's only triggered after
        # init, and only via enable_half_precision). Force every loaded
        # sub-model to fp32 right now so the next synthesize call
        # never raises the "HalfTensor vs FloatTensor" error.
        if not self._config.get("is_half", True):
            try:
                for attr in ("cnhuhbert_model", "bert_model", "vits_model", "t2s_model", "vocoder", "sv_model", "sr_model"):
                    m = getattr(self._pipeline, attr, None)
                    if isinstance(m, torch.nn.Module):
                        try:
                            m.float()
                        except Exception:
                            pass
                self.empty_vram()
                print("  [TTS] Forced all loaded sub-models to fp32.")
            except Exception as exc:
                print(f"  [TTS] fp32 guard warning: {exc}")

        self.logger.info("Models loaded successfully")

    def empty_vram(self):
        """Force PyTorch to release unused cached VRAM immediately."""
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            torch.cuda.ipc_collect()
        gc.collect()
        self.logger.info("VRAM cache cleared.")

    def _get_all_models(self):
        """Helper to find all torch models in the pipeline recursively."""
        models = []
        if not self._pipeline:
            return models
        
        # Check pipeline main attributes
        for attr in ["t2s_model", "vits_model", "cnhuhbert_model"]:
            m = getattr(self._pipeline, attr, None)
            if m and isinstance(m, torch.nn.Module):
                models.append(m)
        
        # Check text_preprocessor for BERT
        tp = getattr(self._pipeline, "text_preprocessor", None)
        if tp:
            m = getattr(tp, "bert_model", None)
            if m and isinstance(m, torch.nn.Module):
                models.append(m)
        
        return models

    def free_models(self):
        """Offload all models from GPU to RAM to free up VRAM for your LLM."""
        models = self._get_all_models()
        if models:
            for m in models:
                m.cpu()
            self.empty_vram()
            self.logger.info(f"Offloaded {len(models)} models to CPU.")
            print(f"VRAM Freed: {len(models)} models moved to CPU.")

    def _resolve_is_half(self, requested: bool) -> bool:
        """Decide whether to actually use fp16.

        - Always False on CPU (fp16 CPU is much slower + less accurate).
        - False on GPUs with < 4 GB total VRAM (RTX 3050 6 GB still passes
          but is borderline; the dtype-mismatch bugs are not worth the
          ~1.5 GB savings).
        - False if the user did not explicitly request it (env opt-in).
        """
        device = str(self._config.get("device", "cpu")).lower()
        if device in ("cpu",) or not device.startswith("cuda"):
            return False
        if not torch.cuda.is_available():
            return False
        try:
            total_gb = torch.cuda.get_device_properties(0).total_memory / (1024 ** 3)
        except Exception:
            total_gb = 0.0
        if total_gb < 4.0:
            return False
        # Honour explicit user request; default to False for safety.
        if not requested:
            return False
        # User asked for fp16 AND we have enough VRAM. Allow it; the
        # _downgrade_to_fp32 helper will catch the rare mismatches.
        return True

    def _downgrade_to_fp32(self) -> bool:
        """Move every loaded sub-model to fp32 in-place. Idempotent.

        Recursively walks every attribute of self._pipeline and casts any
        ``torch.nn.Module`` instance to fp32. Also iterates the module's
        own named_parameters() to catch any buffers/params held by
        sub-components. Returns True if any conversion was performed.
        """
        if not self._pipeline:
            return False
        if not self._config.get("is_half", True):
            return False  # already fp32
        print("  [TTS] Downgrading all models to fp32 (this takes ~2s)…")
        self._config["is_half"] = False
        changed = False
        try:
            visited = set()
            def _recurse(obj, depth=0):
                nonlocal changed
                if depth > 6 or obj is None:
                    return
                oid = id(obj)
                if oid in visited:
                    return
                visited.add(oid)
                if isinstance(obj, torch.nn.Module):
                    try:
                        obj.float()
                        changed = True
                    except Exception:
                        pass
                # Recurse into common container attributes
                for attr in dir(obj):
                    if attr.startswith("_"):
                        continue
                    try:
                        val = getattr(obj, attr, None)
                    except Exception:
                        continue
                    if val is None or isinstance(val, (int, float, bool, str, bytes)):
                        continue
                    if isinstance(val, torch.nn.Module):
                        try:
                            val.float()
                            changed = True
                        except Exception:
                            pass
                    elif isinstance(val, (list, tuple)):
                        for item in val:
                            _recurse(item, depth + 1)
                    elif isinstance(val, dict):
                        for item in val.values():
                            _recurse(item, depth + 1)
            _recurse(self._pipeline)
        except Exception as exc:
            print(f"  [TTS] Downgrade warning: {exc}")
        self.empty_vram()
        if changed:
            print("  [TTS] Downgrade complete; retrying synthesis with fp32.")
        else:
            print("  [TTS] Downgrade no-op (already fp32).")
        return changed

    def reload_models(self):
        """Move models back to GPU if they were offloaded."""
        if not self._pipeline or self._config["device"] != "cuda":
            return
            
        models = self._get_all_models()
        if not models:
            return

        # Check if the first model is on CPU
        try:
            if next(models[0].parameters()).device.type == "cpu":
                print(f"Reloading {len(models)} models to GPU...")
                for m in models:
                    m.cuda()
                self.logger.info("Models reloaded to GPU.")
        except StopIteration:
            pass

    def _build_tts_config_dict(self) -> dict:
        """Build the config dict expected by TTS_Config."""
        return {
            "custom": {
                "device": self._config["device"],
                "is_half": self._config.get("is_half", True),
                "version": self._config.get("version", "v2Pro"),
                "t2s_weights_path": self._config["gpt_weights_path"],
                "vits_weights_path": self._config["sovits_weights_path"],
                "bert_base_path": self._config["bert_base_path"],
                "cnhuhbert_base_path": self._config["cnhuhbert_base_path"],
            }
        }

    @property
    def output_dir(self) -> str:
        return self._output_dir

    @property
    def ref_audio_dir(self) -> str:
        return self._ref_audio_dir

    @property
    def logs_dir(self) -> str:
        return self._logs_dir

    def synthesize(
        self,
        text: str,
        output_path: Optional[str] = None,
        auto_play: bool = False,
        text_lang: Optional[str] = None,
        ref_audio_path: Optional[str] = None,
        prompt_text: Optional[str] = None,
        prompt_lang: Optional[str] = None,
        **kwargs,
    ) -> str:
        self.reload_models()
        if output_path is None:
            output_path = os.path.join(self._output_dir, "output.wav")

        sr, audio_data = self._run_inference(
            text, text_lang, ref_audio_path, prompt_text, prompt_lang, **kwargs
        )

        output_path = os.path.abspath(output_path)
        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        sf.write(output_path, audio_data, sr)

        self.logger.info(f"Synthesized -> {output_path}")
        if os.environ.get("QIQI_TTS_QUIET", "1") != "0":
            # In quiet mode (the default), don't spam stdout. The runner
            # wraps stdout already; this print would just leak through.
            pass
        else:
            print(f"Audio saved to {output_path}")

        if auto_play:
            print("Playing audio...")
            sd.play(audio_data, sr)
            sd.wait()

        return output_path

    def synthesize_to_bytes(
        self,
        text: str,
        media_type: str = "wav",
        text_lang: Optional[str] = None,
        ref_audio_path: Optional[str] = None,
        prompt_text: Optional[str] = None,
        prompt_lang: Optional[str] = None,
        **kwargs,
    ) -> bytes:
        self.reload_models()
        sr, audio_data = self._run_inference(
            text, text_lang, ref_audio_path, prompt_text, prompt_lang, **kwargs
        )

        buf = io.BytesIO()
        if media_type == "wav":
            sf.write(buf, audio_data, sr, format="wav")
        else:
            buf.write(audio_data.tobytes())
        buf.seek(0)

        self.logger.info(f"Synthesized to {len(buf.getvalue()):,} bytes")
        return buf.read()

    def stream_synthesize(
        self,
        text: str,
        auto_play: bool = True,
        text_lang: Optional[str] = None,
        ref_audio_path: Optional[str] = None,
        prompt_text: Optional[str] = None,
        prompt_lang: Optional[str] = None,
        **kwargs,
    ):
        """
        Real-time streaming generator with custom device support and Ultra Gain.
        """
        self.reload_models()
        kwargs["streaming_mode"] = True
        
        generator = self._run_inference_generator(
            text, text_lang, ref_audio_path, prompt_text, prompt_lang, **kwargs
        )

        if not auto_play:
            yield from generator
            return
 
        print("Streaming starting...")
        device_id = getattr(self, "device_id", None)
        worker = None
        
        try:
            for sr, chunk in generator:
                if worker is None:
                    worker = AudioWorker(samplerate=sr, device_id=device_id)

                # ── Intensive Diagnostics ──
                raw_max = np.abs(chunk).max()
                
                # Normalize (int16 -> float32)
                resampled = np.array(chunk).astype(np.float32) / 32768.0
                
                # Moderate Gain (3.0x boost) for quiet hardware (reduced from extreme 6x)
                resampled *= 3.0
                resampled = np.clip(resampled, -1.0, 1.0)
                
                # Convert to Mono (1D array)
                processed_chunk = resampled.flatten()
                
                # Feed the active worker thread
                assert worker is not None
                worker.play(processed_chunk)
                
                yield sr, chunk

        finally:
            # Let the worker finish its queue then stop
            if worker is not None:
                assert worker is not None
                while not worker.queue.empty():
                    time.sleep(0.1)
                time.sleep(0.5) # Final tail
                worker.stop()
            print("\nStreaming finished.")

    def list_ref_audio(self) -> list:
        files = []
        for f in os.listdir(self._ref_audio_dir):
            if f.lower().endswith(('.wav', '.mp3')):
                files.append(os.path.join(self._ref_audio_dir, f))
        return files

    def change_ref_audio(self, ref_audio_path: str, prompt_text: str, prompt_lang: str = "en"):
        self._config["ref_audio_path"] = os.path.abspath(ref_audio_path)
        self._config["ref_text"] = prompt_text
        self._config["ref_lang"] = prompt_lang
        print(f"Reference audio changed to: {ref_audio_path}")

    def _run_inference_generator(self, text: str, text_lang: Optional[str] = None, ref_audio_path: Optional[str] = None, prompt_text: Optional[str] = None, prompt_lang: Optional[str] = None, **kwargs):
        defaults = self._config.get("defaults", {})

        req = {
            "text": text,
            "text_lang": text_lang or defaults.get("text_lang", "en"),
            "ref_audio_path": ref_audio_path or self._config.get("ref_audio_path", ""),
            "prompt_text": prompt_text if prompt_text is not None else self._config.get("ref_text", "i forgot my umbrella again"),
            "prompt_lang": prompt_lang or self._config.get("ref_lang", "en"),
            "top_k": kwargs.get("top_k", defaults.get("top_k", 5)),
            "top_p": kwargs.get("top_p", defaults.get("top_p", 1.0)),
            "temperature": kwargs.get("temperature", defaults.get("temperature", 1.0)),
            "text_split_method": kwargs.get("text_split_method", defaults.get("text_split_method", "cut5")),
            "batch_size": kwargs.get("batch_size", defaults.get("batch_size", 1)),
            "batch_threshold": kwargs.get("batch_threshold", defaults.get("batch_threshold", 0.75)),
            "split_bucket": kwargs.get("split_bucket", defaults.get("split_bucket", True)),
            "speed_factor": kwargs.get("speed_factor", defaults.get("speed_factor", 1.0)),
            "fragment_interval": kwargs.get("fragment_interval", defaults.get("fragment_interval", 0.3)),
            "seed": kwargs.get("seed", defaults.get("seed", -1)),
            "parallel_infer": kwargs.get("parallel_infer", defaults.get("parallel_infer", True)),
            "repetition_penalty": kwargs.get("repetition_penalty", defaults.get("repetition_penalty", 1.35)),
            "sample_steps": kwargs.get("sample_steps", defaults.get("sample_steps", 32)),
            "super_sampling": kwargs.get("super_sampling", defaults.get("super_sampling", False)),
            "streaming_mode": kwargs.get("streaming_mode", defaults.get("streaming_mode", False)),
            "return_fragment": kwargs.get("return_fragment", defaults.get("return_fragment", False)),
            # ── Streaming optimization params (were missing!) ──
            "overlap_length": kwargs.get("overlap_length", defaults.get("overlap_length", 3)),
            "min_chunk_length": kwargs.get("min_chunk_length", defaults.get("min_chunk_length", 8)),
            "fixed_length_chunk": kwargs.get("fixed_length_chunk", defaults.get("fixed_length_chunk", False)),
        }

        start_time = time.time()
        tts_generator = self._pipeline.run(req)
        return tts_generator

    def _run_inference(self, text: str, text_lang: Optional[str] = None, ref_audio_path: Optional[str] = None, prompt_text: Optional[str] = None, prompt_lang: Optional[str] = None, **kwargs) -> tuple:
        start_time = time.time()
        tts_generator = self._run_inference_generator(
            text, text_lang, ref_audio_path, prompt_text, prompt_lang, **kwargs
        )

        audio_chunks = []
        sample_rate = None
        try:
            for sr, chunk in tts_generator:
                sample_rate = sr
                audio_chunks.append(chunk)
        except RuntimeError as exc:
            msg = str(exc)
            # The dreaded "Input type (torch.cuda.FloatTensor) and weight type
            # (torch.cuda.HalfTensor) should be the same" — happens because
            # GPT-SoVITS sub-models (BERT, SV, VITS) don't all share the same
            # autocast policy. The cleanest fix is to fall back to fp32 and
            # retry once.
            if ("should be the same" in msg or "HalfTensor" in msg or "FloatTensor" in msg) and self._config.get("is_half", True):
                if self._downgrade_to_fp32():
                    # Retry once with fp32 models
                    tts_generator = self._run_inference_generator(
                        text, text_lang, ref_audio_path, prompt_text, prompt_lang, **kwargs
                    )
                    for sr, chunk in tts_generator:
                        sample_rate = sr
                        audio_chunks.append(chunk)
                else:
                    raise
            else:
                raise

        if not audio_chunks:
            raise RuntimeError("TTS pipeline returned no audio data.")

        audio_data = np.concatenate(audio_chunks)
        elapsed = time.time() - start_time
        duration = len(audio_data) / sample_rate if sample_rate else 0
        print(f"Generated {duration:.2f}s of audio in {elapsed:.2f}s (RTF: {elapsed/max(duration,0.01):.2f})")

        return sample_rate, audio_data
