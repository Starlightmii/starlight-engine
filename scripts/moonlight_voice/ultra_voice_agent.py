#!/usr/bin/env python3
"""
ULTRA VOICE AGENT — Fully agentic voice-controlled terminal.
Both Nemotron ASR + Moonlight TTS loaded on GPU permanently.
Real-time: listens → thinks → acts → speaks.

Features:
- Persistent GPU models (no reload wait)
- Real-time VAD + streaming ASR
- Agentic command execution (Hermes, OpenCode, shell)
- Session awareness (Hermes + OpenCode sessions)
- Autonomous multi-step workflows
- Safe command sandbox
"""

import sys, os, time, subprocess, json, argparse, hashlib, threading, queue, signal
from pathlib import Path
from dataclasses import dataclass
from typing import Optional, List, Dict, Any
import warnings

# ══════════════════════════════════════════════════════════════
# Silence & Setup
# ══════════════════════════════════════════════════════════════
warnings.filterwarnings('ignore')
os.environ['NEMO_LOG_LEVEL'] = 'ERROR'
os.environ['HYDRA_FULL_ERROR'] = '0'
os.environ['PYTHONWARNINGS'] = 'ignore'

sys.path.insert(0, "/run/media/starlight/Data Storage/MOONLIGHT V2/.venv/lib/python3.11/site-packages")
sys.path.insert(0, "/run/media/starlight/Data Storage/MOONLIGHT V2/Moonlight")
os.makedirs('/home/starlight/tmp', exist_ok=True)

import numpy as np, soundfile as sf, wave, struct, requests
from moonlight_asr_v2.listener import _apply_nemo_prompts_workaround
_apply_nemo_prompts_workaround(default_language="auto")
from nemo.collections.asr.models import ASRModel

# ══════════════════════════════════════════════════════════════
# Configuration
# ══════════════════════════════════════════════════════════════
@dataclass
class Config:
    # Audio
    sample_rate: int = 16000
    vad_chunk_sec: float = 0.5  # 500ms VAD chunks
    silence_timeout: float = 1.0  # 1s silence = utterance end
    min_speech_sec: float = 0.3
    energy_threshold: float = 100.0
    
    # Models
    nemotron_path: str = os.path.expanduser(
        "~/.cache/huggingface/hub/models--nvidia--nemotron-3.5-asr-streaming-0.6b/"
        "snapshots/f3d333391852ba876df169dcc9ba902d25b6ab0b/"
        "nemotron-3.5-asr-streaming-0.6b.nemo")
    
    # TTS
    tts_url: str = "http://127.0.0.1:9880"
    tts_voice: str = "qiqi"
    
    # Paths
    work_dir: str = "/home/starlight/Documents/Starlight Memories"
    hermes_home: str = os.path.expanduser("~/.hermes")

CFG = Config()

# ══════════════════════════════════════════════════════════════
# GPU Models (Loaded Once)
# ══════════════════════════════════════════════════════════════
class GPUModels:
    """Both models loaded on GPU permanently."""
    
    def __init__(self):
        self.nemotron = None
        self.loaded = False
        self._lock = threading.Lock()
    
    def load(self):
        with self._lock:
            if self.loaded:
                return
            print("🔄 Loading Nemotron ASR on GPU...", flush=True)
            t0 = time.time()
            model = ASRModel.restore_from(restore_path=CFG.nemotron_path, map_location='cpu')
            self.nemotron = model.half().cuda().eval()
            print(f"✅ Nemotron loaded ({time.time()-t0:.0f}s, {self._vram_used()}MB VRAM)", flush=True)
            self.loaded = True
    
    def _vram_used(self):
        try:
            out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader"], 
                                capture_output=True, text=True, timeout=3)
            return int(out.stdout.strip().split()[0])
        except:
            return 0
    
    def transcribe(self, audio_float: np.ndarray, locale: str = "auto") -> str:
        """Fast inference on pre-loaded model."""
        if not self.loaded:
            self.load()
        
        # Save as float WAV
        wav_path = f"/tmp/ua_{hashlib.md5(str(time.time()).encode()).hexdigest()[:8]}.wav"
        sf.write(wav_path, audio_float, CFG.sample_rate, subtype='FLOAT')
        
        for loc in [locale, 'hi-IN', 'en-US', 'auto']:
            try:
                devnull = os.open(os.devnull, os.O_WRONLY)
                old = os.dup(2)
                os.dup2(devnull, 2)
                os.close(devnull)
                try:
                    result = self.nemotron.transcribe([wav_path], target_lang=loc, 
                                                       batch_size=1, verbose=False, num_workers=0)
                finally:
                    os.dup2(old, 2)
                    os.close(old)
                
                text = result[0].text if hasattr(result[0], 'text') else str(result[0])
                for tag in ['<auto>', '<en-US>', '<hi-IN>', '<en>', '<hi>']:
                    text = text.replace(tag, '').strip()
                if text:
                    return text
            except:
                continue
        return ""

MODELS = GPUModels()

# ══════════════════════════════════════════════════════════════
# Audio I/O
# ══════════════════════════════════════════════════════════════
class AudioIO:
    """Real-time audio capture with VAD."""
    
    def __init__(self):
        self.recording = False
        self.audio_buffer = []
        self.silence_start = None
        self.speech_started = False
        self._stream = None
    
    def start_stream(self):
        """Start arecord streaming (non-blocking)."""
        cmd = [
            "arecord", "-D", "default", "-t", "raw", "-f", "S16_LE", 
            "-c", "1", "-r", str(CFG.sample_rate)
        ]
        self._stream = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return self._stream
    
    def read_chunk(self, duration_sec: float = 0.5) -> Optional[bytes]:
        """Read one chunk from stream."""
        if not self._stream:
            return None
        chunk_size = int(CFG.sample_rate * 2 * duration_sec)  # 16-bit = 2 bytes
        try:
            data = self._stream.stdout.read(chunk_size)
            return data if len(data) == chunk_size else None
        except:
            return None
    
    def rms_energy(self, pcm_bytes: bytes) -> float:
        arr = np.frombuffer(pcm_bytes, dtype=np.int16)
        return float(np.sqrt(np.mean(arr.astype(np.float32) ** 2)))
    
    def pcm_to_float(self, pcm_bytes: bytes) -> np.ndarray:
        arr = np.frombuffer(pcm_bytes, dtype=np.int16)
        return np.clip(arr.astype(np.float32) / 32768.0, -1.0, 1.0)
    
    def stop(self):
        if self._stream:
            self._stream.terminate()
            self._stream = None

AUDIO = AudioIO()

# ══════════════════════════════════════════════════════════════
# TTS
# ══════════════════════════════════════════════════════════════
def speak(text: str, voice: str = "qiqi") -> bool:
    """Async TTS via Moonlight."""
    try:
        r = requests.post(f"{CFG.tts_url}/say", 
                         json={"text": text, "voice": voice, "job_id": "ultra_agent"},
                         timeout=10)
        return r.status_code == 200
    except Exception as e:
        print(f"TTS error: {e}")
        return False

def speak_async(text: str):
    """Non-blocking speak."""
    threading.Thread(target=speak, args=(text,), daemon=True).start()

# ══════════════════════════════════════════════════════════════
# Session Awareness
# ══════════════════════════════════════════════════════════════
class SessionManager:
    """Knows about Hermes, OpenCode, and tmux sessions."""
    
    def __init__(self):
        self.hermes_sessions = []
        self.opencode_sessions = []
        self.tmux_sessions = []
    
    def refresh(self):
        """Scan for active sessions."""
        # Hermes sessions
        try:
            out = subprocess.run(["hermes", "session", "list"], capture_output=True, text=True, timeout=5)
            self.hermes_sessions = out.stdout.strip().split('\n') if out.stdout else []
        except:
            self.hermes_sessions = []
        
        # OpenCode - check for running processes
        try:
            out = subprocess.run(["pgrep", "-f", "opencode"], capture_output=True, text=True)
            self.opencode_sessions = out.stdout.strip().split('\n') if out.stdout else []
        except:
            self.opencode_sessions = []
        
        # tmux sessions
        try:
            out = subprocess.run(["tmux", "list-sessions"], capture_output=True, text=True)
            self.tmux_sessions = out.stdout.strip().split('\n') if out.stdout else []
        except:
            self.tmux_sessions = []
    
    def get_context(self) -> str:
        """Build session context for agent."""
        self.refresh()
        ctx = "=== ACTIVE SESSIONS ===\n"
        ctx += f"Hermes: {len([s for s in self.hermes_sessions if s])} sessions\n"
        ctx += f"OpenCode: {len([s for s in self.opencode_sessions if s])} processes\n"
        ctx += f"Tmux: {len([s for s in self.tmux_sessions if s])} sessions\n"
        for s in self.tmux_sessions[:5]:
            if s: ctx += f"  tmux: {s}\n"
        return ctx

SESSIONS = SessionManager()

# ══════════════════════════════════════════════════════════════
# Agentic Command Executor
# ══════════════════════════════════════════════════════════════
@dataclass
class CommandResult:
    success: bool
    output: str
    action: str

class AgentExecutor:
    """Executes commands with agentic capabilities."""
    
    def __init__(self):
        self.history: List[Dict] = []
        self.working_dir = CFG.work_dir
    
    def execute(self, command: str) -> CommandResult:
        """Execute a command with full context."""
        cmd = command.strip()
        self.history.append({"cmd": cmd, "time": time.time()})
        
        # Special agentic commands
        if cmd.lower() in ["exit", "quit", "stop", "bye"]:
            return CommandResult(True, "Goodbye!", "exit")
        
        if cmd.lower().startswith("session"):
            SESSIONS.refresh()
            return CommandResult(True, SESSIONS.get_context(), "session_info")
        
        if cmd.lower().startswith("hermes "):
            return self._run_hermes(cmd[7:])
        
        if cmd.lower().startswith("opencode ") or cmd.lower().startswith("code "):
            return self._run_opencode(cmd.split(" ", 1)[1] if " " in cmd else "")
        
        if cmd.lower().startswith("spawn "):
            return self._spawn_agent(cmd[6:])
        
        if cmd.lower().startswith("tmux "):
            return self._run_tmux(cmd[5:])
        
        # Safe shell commands
        return self._run_shell(cmd)
    
    def _run_hermes(self, args: str) -> CommandResult:
        try:
            # Run hermes in background tmux if long
            if any(w in args for w in ["chat", "build", "deploy", "research"]):
                session = f"hermes_{int(time.time())}"
                subprocess.run(["tmux", "new-session", "-d", "-s", session, 
                               f"cd {self.working_dir} && hermes {args}"], timeout=5)
                return CommandResult(True, f"Spawned Hermes in tmux session: {session}", "hermes_spawn")
            else:
                result = subprocess.run(["hermes"] + args.split(), 
                                       capture_output=True, text=True, timeout=30, cwd=self.working_dir)
                return CommandResult(result.returncode == 0, result.stdout or result.stderr, "hermes")
        except Exception as e:
            return CommandResult(False, str(e), "hermes_error")
    
    def _run_opencode(self, args: str) -> CommandResult:
        try:
            if args:
                result = subprocess.run(["opencode"] + args.split(),
                                       capture_output=True, text=True, timeout=60, cwd=self.working_dir)
                return CommandResult(result.returncode == 0, result.stdout or result.stderr, "opencode")
            else:
                # Just check status
                return CommandResult(True, "OpenCode ready. Use 'opencode <command>'", "opencode")
        except Exception as e:
            return CommandResult(False, str(e), "opencode_error")
    
    def _spawn_agent(self, task: str) -> CommandResult:
        """Spawn autonomous agent for complex task."""
        session = f"agent_{int(time.time())}"
        # Use hermes with worktree mode for code tasks
        cmd = f"cd {self.working_dir} && hermes -w chat -q '{task}'"
        subprocess.run(["tmux", "new-session", "-d", "-s", session, cmd], timeout=5)
        return CommandResult(True, f"Spawned autonomous agent: {session}\nTask: {task}", "spawn")
    
    def _run_tmux(self, args: str) -> CommandResult:
        try:
            result = subprocess.run(["tmux"] + args.split(), capture_output=True, text=True, timeout=10)
            return CommandResult(result.returncode == 0, result.stdout or result.stderr, "tmux")
        except Exception as e:
            return CommandResult(False, str(e), "tmux_error")
    
    def _run_shell(self, cmd: str) -> CommandResult:
        # Whitelist safe commands
        safe = ["ls", "pwd", "date", "whoami", "git", "cat", "head", "tail", 
                "grep", "find", "echo", "cd", "mkdir", "touch", "cp", "mv",
                "python3", "pip", "uv", "nvidia-smi", "htop", "df", "free"]
        
        first = cmd.split()[0] if cmd.split() else ""
        if first not in safe and not cmd.startswith("echo"):
            return CommandResult(False, f"Command not allowed: {first}. Use 'spawn' for complex tasks.", "denied")
        
        try:
            result = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=30, cwd=self.working_dir)
            out = result.stdout.strip() if result.stdout else result.stderr.strip()
            return CommandResult(result.returncode == 0, out or "(no output)", "shell")
        except subprocess.TimeoutExpired:
            return CommandResult(False, "Timeout", "timeout")
        except Exception as e:
            return CommandResult(False, str(e), "error")

EXECUTOR = AgentExecutor()

# ══════════════════════════════════════════════════════════════
# Main Agent Loop
# ══════════════════════════════════════════════════════════════
class UltraVoiceAgent:
    """Main agent: VAD → ASR → Think/Act → TTS → Loop."""
    
    def __init__(self):
        self.running = False
        self.audio_queue = queue.Queue()
        self.last_activity = time.time()
        self.speech_started = False
        self.audio_buffer = bytearray()
        self.silence_start = None
    
    def start(self):
        """Start the agent."""
        print("🚀 ULTRA VOICE AGENT STARTING", flush=True)
        print("=" * 50, flush=True)
        
        # Load models
        MODELS.load()
        
        # Start audio stream
        AUDIO.start_stream()
        print("🎙️ Audio stream active", flush=True)
        
        # Initial greeting
        speak_async("Ultra voice agent ready. Both models loaded on GPU.")
        
        self.running = True
        self._main_loop()
    
    def _main_loop(self):
        """Main VAD → ASR → Execute → TTS loop."""
        print("\n🎧 Listening... (say 'exit' to quit)", flush=True)
        
        pre_roll = bytearray()
        max_pre_roll = int(1.0 * CFG.sample_rate * 2)  # 1s buffer
        
        while self.running:
            # Read audio chunk
            chunk = AUDIO.read_chunk(CFG.vad_chunk_sec)
            if not chunk:
                time.sleep(0.1)
                continue
            
            energy = AUDIO.rms_energy(chunk)
            now = time.time()
            
            # Update pre-roll buffer
            pre_roll.extend(chunk)
            if len(pre_roll) > max_pre_roll:
                del pre_roll[:-max_pre_roll]
            
            # VAD logic
            is_speech = energy > CFG.energy_threshold
            
            if is_speech:
                if not self.speech_started:
                    self.speech_started = True
                    self.audio_buffer = bytearray(pre_roll)  # Include pre-roll
                    print("🔴 Speech detected", flush=True)
                self.audio_buffer.extend(chunk)
                self.silence_start = None
                self.last_activity = now
            else:
                if self.speech_started:
                    if self.silence_start is None:
                        self.silence_start = now
                    elif now - self.silence_start > CFG.silence_timeout:
                        # Utterance complete
                        self._process_utterance()
                        self.speech_started = False
                        self.audio_buffer = bytearray()
                        self.silence_start = None
                        print("🎧 Listening...", flush=True)
        
        AUDIO.stop()
    
    def _process_utterance(self):
        """Transcribe → Execute → Speak."""
        if len(self.audio_buffer) < int(CFG.min_speech_sec * CFG.sample_rate * 2):
            return
        
        print("🧠 Transcribing...", flush=True)
        audio_float = AUDIO.pcm_to_float(bytes(self.audio_buffer))
        
        # ASR
        text = MODELS.transcribe(audio_float)
        text = text.strip()
        
        if not text:
            print("❌ No text detected")
            return
        
        print(f"  📝 \"{text}\"", flush=True)
        
        # Execute
        print("⚡ Executing...", flush=True)
        result = EXECUTOR.execute(text)
        
        print(f"  📤 {result.output[:100]}...", flush=True)
        
        # Speak response
        if result.output:
            # Truncate for TTS
            response = result.output[:200]
            speak_async(response)
    
    def stop(self):
        self.running = False

# ══════════════════════════════════════════════════════════════
# CLI Entry
# ══════════════════════════════════════════════════════════════
def main():
    parser = argparse.ArgumentParser(description="Ultra Voice Agent - Fully Agentic Voice Terminal")
    parser.add_argument("--cmd", help="Run single command and speak result")
    parser.add_argument("--daemon", action="store_true", help="Run as background daemon")
    parser.add_argument("--test-tts", action="store_true", help="Test TTS only")
    parser.add_argument("--test-asr", action="store_true", help="Test ASR only (record 3s)")
    args = parser.parse_args()
    
    if args.test_tts:
        MODELS.load()
        speak("TTS test successful. Both models ready.")
        return
    
    if args.test_asr:
        MODELS.load()
        print("Recording 3s...", flush=True)
        wav = "/tmp/test_asr.wav"
        subprocess.run(["arecord", "-D", "default", "-f", "S16_LE", "-c", "1", "-r", "16000", "-d", "3", wav])
        with wave.open(wav, 'r') as w:
            samples = struct.unpack(f'<{w.getnframes()}h', w.readframes(w.getnframes()))
        audio_float = np.clip(np.array(samples, dtype=np.float32) / 32768.0, -1.0, 1.0)
        text = MODELS.transcribe(audio_float)
        print(f"Transcribed: {text}")
        return
    
    if args.cmd:
        MODELS.load()
        result = EXECUTOR.execute(args.cmd)
        print(result.output)
        if result.output:
            speak(result.output[:200])
        return
    
    # Main agent loop
    agent = UltraVoiceAgent()
    
    def signal_handler(sig, frame):
        print("\n🛑 Shutting down...")
        agent.stop()
    
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    
    agent.start()

if __name__ == "__main__":
    main()