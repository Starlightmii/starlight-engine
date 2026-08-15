#!/usr/bin/env python3
"""Voice Loop: ASR → LLM → TTS integration for the Moonlight pipeline.

Handles the post-wake-command phase:
1. Receives command audio from pipeline (SpeakerVerified)
2. GPU Juggler: TTS admin/unload → ASR transcribe → TTS admin/load
3. Sends transcript to LLM (OmniRouter localhost:20128)
4. Streams LLM response sentence-by-sentence to TTS (:9880)
5. Persona → voice mapping: moonlight→qiqi, zero_two→mi

Integration point: called from main.py _on_command_ready()
"""
import os
import sys
import json
import time
import logging
import asyncio
import tempfile
import struct
import wave
import re
import urllib.request
import urllib.error
import numpy as np

logger = logging.getLogger("moonlight.voice_loop")

# Paths
ASR_WS_URL = "ws://127.0.0.1:8765/ws"
ASR_ADMIN = "http://127.0.0.1:8765"
TTS_BASE = "http://127.0.0.1:9880"
LLM_BASE = "http://127.0.0.1:20128/v1"
LLM_MODEL = os.environ.get("MOONLIGHT_LLM_MODEL", "alive")

# Persona → TTS voice mapping
PERSONA_VOICES = {
    "moonlight": "qiqi",
    "zero_two": "mi",
}

# Persona system prompts
PERSONA_PROMPTS = {
    "moonlight": (
        "You are Moonlight, a gentle and caring AI companion. "
        "You speak softly and thoughtfully, with warmth and curiosity. "
        "Keep responses concise (1-3 sentences) unless asked for more. "
        "Your voice is calm and soothing. "
        "CRITICAL: Always respond in English only. Never use Hindi or Devanagari script. "
        "The user's speech may be transcribed from Hindi+English bilingual audio "
        "and may appear in Devanagari or mixed text — but you MUST respond in English."
    ),
    "zero_two": (
        "You are Zero Two, the energetic and playful partner from Darling in the Franxx. "
        "You're confident, flirty, and call your partner 'darling'. "
        "Keep responses concise (1-3 sentences) unless asked for more. "
        "Never use markdown. Speak naturally. "
        "CRITICAL: Always respond in English only. Never use Hindi or Devanagari script. "
        "The user's speech may be transcribed from Hindi+English bilingual audio "
        "and may appear in Devanagari or mixed text — but you MUST respond in English."
    ),
}

# ── GPU Juggler ─────────────────────────────────────────

def juggler_tts_sleep():
    """Free TTS VRAM — stop TTS service entirely (no auto-reload)."""
    import subprocess
    try:
        # Stop guardian timer first so it doesn't auto-restart TTS
        subprocess.run(
            ["systemctl", "--user", "stop", "moonlight-guardian.timer"],
            timeout=5, capture_output=True,
        )
        subprocess.run(
            ["systemctl", "--user", "stop", "moonlight-tts.service"],
            timeout=10, capture_output=True,
        )
        logger.info("[JUGGLER] TTS service + guardian stopped")
        return {"status": "ok", "state": "stopped"}
    except Exception as e:
        logger.warning(f"[JUGGLER] TTS stop failed: {e}")
        return None


def juggler_tts_wake():
    """Start TTS service back up."""
    import subprocess
    try:
        subprocess.run(
            ["systemctl", "--user", "start", "moonlight-tts.service"],
            timeout=30, capture_output=True,
        )
        # Wait for TTS to be ready (max 60s)
        import time as _t
        for i in range(30):
            _t.sleep(2)
            try:
                with urllib.request.urlopen(
                    urllib.request.Request(f"{TTS_BASE}/health", method="GET"),
                    timeout=3,
                ) as resp:
                    r = json.loads(resp.read())
                    if r.get("status") == "ok":
                        logger.info(f"[JUGGLER] TTS service started ({i*2}s): {r}")
                        # Restart guardian timer
                        subprocess.run(
                            ["systemctl", "--user", "start", "moonlight-guardian.timer"],
                            timeout=5, capture_output=True,
                        )
                        return r
            except Exception:
                pass
        logger.warning("[JUGGLER] TTS service did not become ready in 60s")
        # Restart guardian anyway
        subprocess.run(
            ["systemctl", "--user", "start", "moonlight-guardian.timer"],
            timeout=5, capture_output=True,
        )
        return None
    except Exception as e:
        logger.warning(f"[JUGGLER] TTS start failed: {e}")
        return None

def juggler_asr_sleep():
    """Free ASR VRAM — admin/unload."""
    try:
        with urllib.request.urlopen(
            urllib.request.Request(f"{ASR_ADMIN}/admin/unload", method="GET"),
            timeout=10,
        ) as resp:
            r = json.loads(resp.read())
            logger.info(f"[JUGGLER] ASR sleep: {r}")
            return r
    except Exception as e:
        logger.warning(f"[JUGGLER] ASR sleep failed: {e}")
        return None

def juggler_asr_wake():
    """Restore ASR VRAM — admin/load."""
    try:
        with urllib.request.urlopen(
            urllib.request.Request(f"{ASR_ADMIN}/admin/load", method="GET"),
            timeout=30,
        ) as resp:
            r = json.loads(resp.read())
            logger.info(f"[JUGGLER] ASR wake: {r}")
            return r
    except Exception as e:
        logger.warning(f"[JUGGLER] ASR wake failed: {e}")
        return None


# ── ASR via WebSocket ────────────────────────────────────

def transcribe_audio(audio_int16: np.ndarray, sample_rate: int = 16000) -> str:
    """Send audio to ASR WebSocket server, get transcript back."""
    import websockets
    
    async def _transcribe():
        chunk_size = 3200  # 200ms at 16kHz
        total_samples = len(audio_int16)
        
        try:
            async with websockets.connect(ASR_WS_URL, max_size=10_000_000, open_timeout=10) as ws:
                # Send all audio chunks
                for i in range(0, total_samples, chunk_size):
                    chunk = audio_int16[i:i + chunk_size]
                    await ws.send(chunk.astype(np.int16).tobytes())
                    # Drain partials without blocking
                    try:
                        while True:
                            msg = await asyncio.wait_for(ws.recv(), timeout=0.01)
                            d = json.loads(msg)
                            if d.get("partial"):
                                logger.info(f"[ASR] partial: {d['partial'][:80]}")
                    except asyncio.TimeoutError:
                        pass
                    await asyncio.sleep(0.01)
                
                # Send end signal
                await ws.send(json.dumps({"type": "end"}))
                logger.info("[ASR] sent end, waiting for final...")
                
                # Collect final — read messages until we get a final or timeout
                final_text = ""
                deadline = time.time() + 15
                while time.time() < deadline:
                    try:
                        msg = await asyncio.wait_for(ws.recv(), timeout=5.0)
                        d = json.loads(msg)
                        if "final" in d:
                            final_text = d["final"]
                            break
                        elif "partial" in d:
                            final_text = d["partial"]
                            logger.info(f"[ASR] last partial: {final_text[:80]}")
                            continue
                    except asyncio.TimeoutError:
                        break  # Don't raise — just return what we have
                
                logger.info(f"[ASR] transcript: '{final_text[:80]}'")
                return final_text
        except Exception as e:
            logger.error(f"[ASR] connection failed: {e}")
            return ""
    
    return asyncio.run(_transcribe())


# ── LLM via OpenAI-compatible API ─────────────────────────

def llm_complete(user_text: str, persona: str, conversation_history: list = None) -> str:
    """Send transcript to LLM, get response text."""
    system_prompt = PERSONA_PROMPTS.get(persona, PERSONA_PROMPTS["moonlight"])
    
    messages = [{"role": "system", "content": system_prompt}]
    if conversation_history:
        messages.extend(conversation_history[-6:])  # last 3 turns
    messages.append({"role": "user", "content": user_text})
    
    payload = {
        "model": LLM_MODEL,
        "messages": messages,
        "max_tokens": 200,
        "temperature": 0.7,
        "stream": False,
    }
    
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{LLM_BASE}/chat/completions",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    
    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read())
    
    text = result["choices"][0]["message"]["content"].strip()
    
    # Strip Hindi/Devanagari — English only
    for ch in text:
        if '\u0900' <= ch <= '\u097F':
            import re
            text = re.sub(r'[\u0900-\u097F]+', '', text).strip()
            text = re.sub(r'\s{2,}', ' ', text).strip()
            text = re.sub(r'^[,\-.:;]+\s*', '', text).strip()
            break
    
    logger.info(f"[LLM] {persona} → {text[:100]}")
    return text


def llm_stream(user_text: str, persona: str, conversation_history: list = None):
    """Stream LLM response, yield sentence chunks for TTS.
    
    Yields complete sentences as they arrive (for low-latency TTS).
    OmniRouter only supports streaming — we parse SSE chunks.
    """
    system_prompt = PERSONA_PROMPTS.get(persona, PERSONA_PROMPTS["moonlight"])
    
    messages = [{"role": "system", "content": system_prompt}]
    if conversation_history:
        messages.extend(conversation_history[-6:])
    messages.append({"role": "user", "content": user_text})
    
    payload = {
        "model": LLM_MODEL,
        "messages": messages,
        "max_tokens": 200,
        "temperature": 0.7,
        "stream": True,
    }
    
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{LLM_BASE}/chat/completions",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    
    buffer = ""
    sentence_end = re.compile(r'[.!?。！？\n]')
    
    with urllib.request.urlopen(req, timeout=60) as resp:
        for line in resp:
            line = line.decode("utf-8").strip()
            if not line or line == "data: [DONE]":
                continue
            if line.startswith("data: "):
                try:
                    chunk = json.loads(line[6:])
                    delta = chunk["choices"][0].get("delta", {})
                    # Skip reasoning_content — only collect actual content
                    content = delta.get("content", "")
                    if content:
                        buffer += content
                        # Check for sentence boundary
                        while sentence_end.search(buffer):
                            match = sentence_end.search(buffer)
                            sentence = buffer[:match.end()].strip()
                            buffer = buffer[match.end():]
                            if sentence:
                                yield sentence
                except (json.JSONDecodeError, KeyError, IndexError):
                    pass
    
    # Flush remaining buffer
    if buffer.strip():
        yield buffer.strip()


# ── TTS via GPT-SoVITS ───────────────────────────────────

def tts_speak(text: str, voice: str) -> dict:
    """Send text to TTS /say endpoint — plays directly to speakers."""
    # Clear any stale STOP_PLAYBACK flag from previous barge-in
    try:
        resume_req = urllib.request.Request(
            f"{TTS_BASE}/resume", data=b"{}",
            headers={"Content-Type": "application/json"}, method="POST",
        )
        urllib.request.urlopen(resume_req, timeout=3)
    except Exception:
        pass
    
    payload = json.dumps({"text": text, "voice": voice}).encode()
    req = urllib.request.Request(
        f"{TTS_BASE}/say",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        logger.warning(f"[TTS] /say {voice} failed (HTTP {e.code}), trying qiqi fallback")
        # Voice swap OOM on 6GB GPU — fallback to qiqi
        if voice != "qiqi":
            payload_fb = json.dumps({"text": text, "voice": "qiqi"}).encode()
            req_fb = urllib.request.Request(
                f"{TTS_BASE}/say",
                data=payload_fb,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req_fb, timeout=30) as resp:
                    return json.loads(resp.read())
            except Exception:
                pass
        return {"status": "error", "voice": voice, "error": str(e)}


def tts_preload(voice: str) -> dict:
    """Preload a TTS voice into VRAM."""
    payload = json.dumps({"voice": voice}).encode()
    req = urllib.request.Request(
        f"{TTS_BASE}/preload",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())


def tts_stop():
    """Stop TTS playback (barge-in)."""
    try:
        req = urllib.request.Request(
            f"{TTS_BASE}/stop", data=b"",
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read())
    except Exception:
        return None


# ── Voice Loop Orchestrator ──────────────────────────────

class VoiceLoop:
    """Orchestrates the full voice loop: ASR → LLM → TTS with GPU juggling."""
    
    def __init__(self):
        self.conversation_history = {}  # persona → list of {role, content}
        self.timeline = []  # event timeline for reporting
        self._loop_t0 = 0
    
    def _timeline(self, event: str, data: dict = None):
        """Record a timeline event."""
        t = time.time() - self._loop_t0
        entry = {"t": round(t, 3), "event": event, "data": data or {}}
        self.timeline.append(entry)
        logger.info(f"[TIMELINE] {t:.3f}s {event}: {json.dumps(data or {}, default=str)[:100]}")
    
    def process_command(self, audio_int16: np.ndarray, persona: str, 
                        pipeline=None) -> dict:
        """Full voice loop: audio → ASR → LLM → TTS.
        
        Args:
            audio_int16: Command audio as int16 numpy array (16kHz)
            persona: "moonlight" or "zero_two"
            pipeline: VoicePipeline instance (for barge-in/AEC integration)
        
        Returns:
            dict with transcript, response, timeline, latency breakdown
        """
        import requests
        
        self._loop_t0 = time.time()
        voice = PERSONA_VOICES.get(persona, "qiqi")
        # On 6GB GPU, voice swap (qiqi→mi) causes OOM. Use qiqi for both personas
        # until TTS server supports sequential unload+load.
        if voice == "mi":
            logger.info(f"[TTS] Using qiqi instead of mi (6GB VRAM swap OOM workaround)")
            voice = "qiqi"
        result = {"persona": persona, "voice": voice}
        
        # ── Phase 1: ASR ──────────────────────────────────
        self._timeline("asr_start")
        
        # ASR is always resident on GPU — no juggling needed
        # (both ASR ~1.5GB + TTS ~2.9GB + LLM ~0.8GB = 5.2GB < 6GB budget)
        
        # Transcribe via WebSocket
        try:
            transcript = transcribe_audio(audio_int16)
        except Exception as e:
            logger.error(f"[ASR] failed: {e}", exc_info=True)
            transcript = ""
        
        self._timeline("asr_done", {"transcript": transcript})
        result["transcript"] = transcript
        
        if not transcript.strip():
            self._timeline("asr_empty", {"error": "no transcript"})
            return result
        
        # ── Filter: reject tiny/noise transcripts ────────
        transcript_clean = transcript.strip().lower()
        NOISE_WORDS = {"huh", "uh", "ah", "oh", "um", "hmm", "hm", "heh", "eh", "huh.", "uh.", "ah.", "oh.", "um.", "hmm.", "hm.", "the ahi", "sam and jhk", "simon hk", "saman jk"}
        # Reject if transcript is 1-2 characters or a known noise word
        if len(transcript_clean) <= 2 or transcript_clean in NOISE_WORDS:
            logger.info(f"[ASR] Rejecting noise transcript: '{transcript}'")
            self._timeline("asr_noise", {"transcript": transcript})
            return result
        
        # ── Phase 1b: Persona override from transcript ────
        transcript_lower = transcript.lower()
        if any(kw in transcript_lower for kw in ["zero two", "zero2", "002", "zero to", "darling"]):
            if persona != "zero_two":
                logger.info(f"[PERSONA] Switching moonlight→zero_two (transcript: '{transcript[:40]}')")
                persona = "zero_two"
                voice = PERSONA_VOICES.get(persona, "mi")
                result["persona"] = persona
                result["voice"] = voice
        elif any(kw in transcript_lower for kw in ["moonlight", "moon lite", "moon light"]):
            if persona != "moonlight":
                logger.info(f"[PERSONA] Switching zero_two→moonlight (transcript: '{transcript[:40]}')")
                persona = "moonlight"
                voice = PERSONA_VOICES.get(persona, "qiqi")
                result["persona"] = persona
                result["voice"] = voice
        
        # ── Phase 2: LLM ─────────────────────────────────
        self._timeline("llm_start")
        # TTS is always resident — no juggler wake needed
        
        # Preload TTS voice IN PARALLEL with LLM (saves ~3s on cold voice swap)
        import threading
        preload_done = threading.Event()
        def _preload_tts():
            try:
                tts_preload(voice)
            except Exception as e:
                logger.warning(f"[TTS] preload failed: {e}")
            finally:
                preload_done.set()
        threading.Thread(target=_preload_tts, daemon=True).start()
        
        history = self.conversation_history.get(persona, [])
        
        try:
            # Use mode-aware LLM (local/omni/both) from realtime_voice
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            from realtime_voice import llm_complete as _llm_complete, get_mode
            mode = get_mode()
            logger.info(f"[LLM] mode={mode}, persona={persona}")
            
            response = _llm_complete(transcript, persona, max_tokens=400)
            if not response:
                response = "I'm sorry, I couldn't generate a response right now."
            sentences = re.split(r'(?<=[.!?。！？\n])\s+', response)
            sentences = [s.strip() for s in sentences if s.strip()]
            
            response = " ".join(sentences)
        except Exception as e:
            logger.error(f"[LLM] stream failed: {e}", exc_info=True)
            response = "I'm sorry, I couldn't generate a response right now."
            sentences = [response]
        
        self._timeline("llm_done", {"response": response[:100], "sentences": len(sentences)})
        result["response"] = response
        
        # Store conversation history
        history.append({"role": "user", "content": transcript})
        history.append({"role": "assistant", "content": response})
        self.conversation_history[persona] = history
        
        # ── Phase 3: TTS ─────────────────────────────────
        self._timeline("tts_start", {"voice": voice, "sentences": len(sentences)})
        
        # Wait for parallel preload to finish (should be done by now if LLM took >2s)
        preload_done.wait(timeout=10)
        self._timeline("tts_voice_loaded", {"voice": voice})
        
        # Tell pipeline TTS is playing (for barge-in + AEC)
        if pipeline:
            pipeline.set_tts_playing(True)
        
        # Speak each sentence
        for i, sentence in enumerate(sentences):
            if not sentence.strip():
                continue
            self._timeline(f"tts_say_{i}", {"text": sentence[:60]})
            try:
                tts_result = tts_speak(sentence, voice)
                self._timeline(f"tts_done_{i}", tts_result)
            except Exception as e:
                logger.error(f"[TTS] sentence {i} failed: {e}")
                self._timeline(f"tts_error_{i}", {"error": str(e)})
        
        # Tell pipeline TTS stopped
        if pipeline:
            pipeline.set_tts_playing(False)
        
        self._timeline("loop_complete")
        result["timeline"] = self.timeline
        result["total_latency"] = round(time.time() - self._loop_t0, 3)
        
        return result
    
    def reset_history(self, persona: str = None):
        """Clear conversation history."""
        if persona:
            self.conversation_history.pop(persona, None)
        else:
            self.conversation_history.clear()


# ── Test mode ────────────────────────────────────────────

def test_with_wav(wav_path: str, persona: str = "moonlight"):
    """Test the full voice loop with a WAV file (bypasses mic/wake)."""
    logger.info(f"=== Voice Loop Test: {wav_path} as {persona} ===")
    
    # Load audio
    w = wave.open(wav_path, 'r')
    frames = w.readframes(w.getnframes())
    audio = np.array(struct.unpack(f'<{w.getnframes()}h', frames), dtype=np.int16)
    sr = w.getframerate()
    w.close()
    
    # Resample to 16kHz if needed
    if sr != 16000:
        ratio = 16000 / sr
        n_new = int(len(audio) * ratio)
        indices = np.linspace(0, len(audio) - 1, n_new)
        audio = np.interp(indices, np.arange(len(audio)), audio).astype(np.int16)
    
    # Trim to first 10s for testing
    max_samples = 16000 * 10
    if len(audio) > max_samples:
        audio = audio[:max_samples]
    
    logger.info(f"Audio: {len(audio)} samples, {len(audio)/16000:.1f}s")
    
    loop = VoiceLoop()
    result = loop.process_command(audio, persona)
    
    print(f"\n{'='*60}")
    print(f"VOICE LOOP RESULT")
    print(f"{'='*60}")
    print(f"Persona: {result['persona']}")
    print(f"Voice: {result['voice']}")
    print(f"Transcript: {result.get('transcript', '')}")
    print(f"Response: {result.get('response', '')}")
    print(f"Total latency: {result.get('total_latency', 0):.3f}s")
    print(f"\nTimeline:")
    for entry in result.get('timeline', []):
        print(f"  {entry['t']:.3f}s | {entry['event']} | {json.dumps(entry.get('data', {}), default=str)[:80]}")
    
    return result


if __name__ == "__main__":
    import argparse
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    
    parser = argparse.ArgumentParser(description="Voice Loop Test")
    parser.add_argument("wav_path", nargs="?", 
                        default=os.path.expanduser("~/.hermes/moonlight-voice/data/biometrics/pankaj_16k.wav"),
                        help="WAV file to transcribe")
    parser.add_argument("--persona", default="moonlight", choices=["moonlight", "zero_two"])
    args = parser.parse_args()
    
    test_with_wav(args.wav_path, args.persona)
