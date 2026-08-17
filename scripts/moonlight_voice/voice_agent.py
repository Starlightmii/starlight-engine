#!/usr/bin/env python3
"""VOICE AGENT — Voice-to-command-to-response workflow.
listens → transcribes (Nemotron) → executes tool → speaks (TTS via Moonlit)

Usage:
  python3 ~/voice_agent.py        # Interactive voice mode
  python3 ~/voice_agent.py --once  # Single recording → command → response

Environment:
  - TTS at http://127.0.0.1:9880 (Moonlight Zero Two voice)
  - ASR model at ~/.cache/huggingface/hub/models--nvidia--nemotron-3.5-asr-streaming-0.6b/
"""

import sys, os, time, subprocess, json, argparse, hashlib

# Tekstest script
os.environ['NEMO_LOG_LEVEL'] = 'ERROR'
os.environ['HYDRA_FULL_ERROR'] = '0'

sys.path.insert(0, "/run/media/starlight/Data Storage/MOONLIGHT V2/.venv/lib/python3.11/site-packages")
sys.path.insert(0, "/run/media/starlight/Data Storage/MOONLIGHT V2/Moonlight")

os.makedirs('/home/starlight/tmp', exist_ok=True)

from moonlight_asr_v2.listener import _apply_nemo_prompts_workaround
_apply_nemo_prompts_workaround(default_language="auto")
from nemo.collections.asr.models import ASRModel
import numpy as np, soundfile as sf, wave, struct, requests

# ═══════════════════════════════════════════════
# Config
# ═══════════════════════════════════════════════
PROMPT = "You are Starlight, a helpful AI assistant. Be concise and direct. Use the TTS endpoint for responses."
TTS_URL = "http://127.0.0.1:9880"
SAMPLES_TO_RECORD = 48000  # 3s at 16kHz

MODELS = {
    "nemotron": {
        "path": os.path.expanduser("~/.cache/huggingface/hub/models--nvidia--nemotron-3.5-asr-streaming-0.6b/snapshots/f3d333391852ba876df169dcc9ba902d25b6ab0b/nemotron-3.5-asr-streaming-0.6b.nemo"),
        "model": None
    }
}

# ═══════════════════════════════════════════════
# Functions
# ═══════════════════════════════════════════════
def load_models():
    """Load Nemotron once at startup."""
    print("Loading models...", flush=True)
    t0 = time.time()
    for name, cfg in MODELS.items():
        model = MODELS[name]["model"] = ASRModel.restore_from(restore_path=cfg["path"], map_location='cpu')
        model = model.half().cuda().eval()
        print(f"✅ {name}: {time.time()-t0:.0f}s", flush=True)

def transcribe_ns(model, wav_path, locale="auto"):
    """Quick transcribe, return text."""
    with wave.open(wav_path, 'r') as w:
        samples = struct.unpack(f'<{w.getnframes()}h', w.readframes(w.getnframes()))
    audio_float = np.clip(np.array(samples, dtype=np.float32) / 32768.0, -1.0, 1.0)
    float_wav = f"/tmp/tts_{hashlib.md5(wav_path.encode()).hexdigest()[:6]}.wav"
    sf.write(float_wav, audio_float, 16000, subtype='FLOAT')
    
    for loc in [locale, 'hi-IN', 'en-US', 'auto']:
        try:
            result = model.transcribe([float_wav], target_lang=loc, batch_size=1, verbose=False, num_workers=0)
            text = result[0].text if hasattr(result[0], 'text') else str(result[0])
            return text.strip()
        except:
            continue
    return ""

def record_audio(wav_path, duration_sec=3):
    """Record audio to file via arecord."""
    result = subprocess.run([
        "arecord", "-D", "default", "-f", "S16_LE", "-c", "1",
        "-r", "16000", "-d", str(duration_sec), wav_path
    ], capture_output=True, timeout=duration_sec+2)
    return result.returncode == 0

def run_command(cmd_text):
    """Run a command and return output. Limited to safe operations."""
    # Whitelist of commands Helps can run
    safe_prefixes = ["echo", "ls", "pwd", "date", "whoami", "uv", "pip", "git", "hermes", 
                     "echo\"", "echo '", "echo ", "cat ", "head ", "tail "]
    
    cmd = cmd_text.strip()
    if not any(cmd.startswith(p) for p in safe_prefixes):
        return f"Command not allowed: {cmd[:50]}..."
    
    try:
        result = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=30)
        return result.stdout.strip() if result.stdout else result.stderr.strip()
    except subprocess.TimeoutExpired:
        return "Command timed out"
    except Exception as e:
        return f"Error: {e}"

def speak(text):
    """Speak via Moonlight TTS (Zero Two voice)."""
    try:
        # Use the speaking endpoint
        r = requests.post(f"{TTS_URL}/say", json={"text": text, "job_id": "voice_agent"}, timeout=5)
        return r.status_code == 200
    except:
        return False

def transcribe_with_healing(text):
    """Fix common ASR mistakes."""
    # Fix common Unicode issues
    replacements = {
        '\u200b': '',  # zero-width space
        '\uf02d': '',  # emoji placeholder
        '  ': ' ',    # double space
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    return text.strip()

def voice_agent_once():
    """Single step: record → transcribe → command → speak."""
    print("\nRecording (3s)...", flush=True)
    wav = "/tmp/voice_agent.wav"
    if not record_audio(wav, 3):
        print("❌ Recording failed")
        return
    
    print("Transcribing...", flush=True)
    text = transcribe_ns(MODELS["nemotron"]["model"], wav, "auto")
    text = transcribe_with_healing(text)
    
    if not text:
        print("❌ No speech detected")
        return
    
    print(f"  Heard: {text}", flush=True)
    
    # Run command
    print(f"  → {text}", flush=True)
    result = run_command(text)
    print(f"  Output: {result[:100]}...", flush=True)
    
    # Speak response
    if result:
        print("Speaking response...", flush=True)
        speak(result[:50])  # TTS has length limits

def voice_agent_continuous():
    """Continuous mode: listen forever."""
    print("🎙️ Voice Agent active. Say 'exit' to quit.", flush=True)
    n = 0
    while True:
        wav = f"/tmp/va_{n%5}.wav"
        n += 1
        
        print(f"[{n}] Recording...", flush=True)
        record_audio(wav, 3)
        
        text = transcribe_ns(MODELS["nemotron"]["model"], wav, "auto")
        text = transcribe_with_healing(text)
        
        print(f"  → {text}", flush=True)
        
        if "exit" in text.lower() or "quit" in text.lower():
            print("Goodbye!")
            break
        
        result = run_command(text)
        print(f"  {result}", flush=True)
        
        if result:
            speak(result[:50])

# ═══════════════════════════════════════════════
# Main
# ═══════════════════════════════════════════════
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="Single recording mode")
    parser.add_argument("--cmd", help="Run command directly and speak result")
    args = parser.parse_args()
    
    # Load models
    load_models()
    
    if args.cmd:
        result = run_command(args.cmd)
        print(result)
        speak(result[:50])
    elif args.once:
        voice_agent_once()
    else:
        voice_agent_continuous()
    
    print("✅ Done")