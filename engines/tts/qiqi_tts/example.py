"""
Qiqi TTS — Example Usage
=========================
Run from the my_testing/ directory:
    python qiqi_tts/example.py --demo interactive

Or:
    python -m qiqi_tts.example --demo basic
"""

import os
import sys

# Ensure the parent dir (my_testing/) is in path so `from qiqi_tts import ...` works
_this_dir = os.path.dirname(os.path.abspath(__file__))
_parent_dir = os.path.dirname(_this_dir)
if _parent_dir not in sys.path:
    sys.path.insert(0, _parent_dir)

from qiqi_tts import QiqiTTS


def demo_basic():
    """Basic text-to-speech: generate a WAV file to output/ folder."""
    print("\n" + "="*50)
    print("  DEMO 1: Basic Text-to-Speech")
    print("="*50)

    tts = QiqiTTS()

    # Output goes to qiqi_tts/output/ by default
    output = tts.synthesize(
        text="Hello! I am Qiqi. Nice to meet you!",
        auto_play=True  # Plays hardware audio immediately!
    )
    print(f"Saved to: {output}")


def demo_bytes():
    """Get audio as bytes — useful for streaming to your AI waifu pipeline."""
    print("\n" + "="*50)
    print("  DEMO 2: Audio as Bytes (for Ollama integration)")
    print("="*50)

    tts = QiqiTTS()
    audio_bytes = tts.synthesize_to_bytes("I am your AI companion!")
    print(f"Got {len(audio_bytes):,} bytes of audio data")
    print("You can send these bytes directly to your waifu audio player!")


def demo_interactive():
    """Interactive mode — type text, hear Qiqi speak it."""
    print("\n" + "="*50)
    print("  DEMO 3: Interactive TTS Mode")
    print("="*50)

    tts = QiqiTTS()

    # Show available reference audio files
    ref_files = tts.list_ref_audio()
    print(f"\nAvailable reference audio files ({len(ref_files)}):")
    for f in ref_files:
        print(f"  - {os.path.basename(f)}")

    print("\nType your text and press Enter. Type 'exit' to quit.\n")

    while True:
        user_text = input("You: ").strip()

        if user_text.lower() in ["exit", "quit", "q"]:
            print("Goodbye!")
            break

        if not user_text:
            continue

        # Output to qiqi_tts/output/
        output_path = os.path.join(tts.output_dir, "interactive_output.wav")
        tts.synthesize(text=user_text, output_path=output_path, auto_play=True)


def demo_ollama():
    """
    AI Waifu Mode: Ollama generates text, Qiqi speaks it.
    (Requires ollama running locally)
    """
    print("\n" + "="*50)
    print("  DEMO 4: Ollama + Qiqi TTS (AI Waifu)")
    print("="*50)

    try:
        import requests
    except ImportError:
        print("Install 'requests' to run this demo: pip install requests")
        return

    tts = QiqiTTS()
    output_path = os.path.join(tts.output_dir, "waifu_output.wav")

    print("\nChat with your AI waifu! Type 'exit' to quit.\n")

    while True:
        user_text = input("You: ").strip()

        if user_text.lower() in ["exit", "quit", "q"]:
            print("Goodbye!")
            break

        if not user_text:
            continue

        # Step 1: Get response from Ollama
        try:
            resp = requests.post(
                "http://localhost:11434/api/generate",
                json={
                    "model": "llama3.2",  # change to your preferred model
                    "prompt": user_text,
                    "stream": False,
                    "system": "You are Qiqi, a cute and caring AI companion. Keep responses short (1-2 sentences).",
                },
                timeout=30,
            )
            ai_response = resp.json().get("response", "I don't know what to say...")
        except Exception as e:
            print(f"Ollama error: {e}")
            ai_response = "Sorry, I couldn't connect to my brain right now."

        print(f"Qiqi: {ai_response}")

        # Step 2: Speak the response with Qiqi's voice
        tts.synthesize(text=ai_response, output_path=output_path, auto_play=True)

        # Step 3: Offload VRAM so Ollama runs faster next turn!
        tts.free_models()

def demo_stream_audio():
    """Real-time audio streaming generation (zero latency playback)."""
    print("\n" + "="*50)
    print("  DEMO 5: Real-Time Audio Streaming")
    print("="*50)
    tts = QiqiTTS()
    
    text = (
        "This is a test of real-time streaming text to speech. "
        "You should hear my voice almost immediately, before the "
        "entire sentence has even finished generating!"
    )
    print(f"Generating: {text}\n")
    
    # This generator yields audio chunks and plays them instantly via sounddevice
    for sr, chunk in tts.stream_synthesize(text, auto_play=True):
        print(".", end="", flush=True)
    print("\nDone streaming!")

def demo_vram_optimization():
    """Demonstrates loading models, speaking, and freeing VRAM."""
    print("\n" + "="*50)
    print("  DEMO 6: VRAM Optimization")
    print("="*50)
    tts = QiqiTTS()
    
    tts.synthesize("I am loaded in your VRAM right now.", auto_play=True)
    
    print("\n--- Offloading models to CPU to save VRAM for your LLM... ---")
    tts.free_models()
    
    print("\nWaiting 2 seconds... check your VRAM/Task Manager!")
    import time; time.sleep(2)
    
    print("\n--- Speaking again (models will auto-reload to GPU)... ---")
    tts.synthesize("I'm back in VRAM and speaking again!", auto_play=True)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Qiqi TTS Examples")
    parser.add_argument(
        "--demo",
        choices=["basic", "bytes", "interactive", "ollama", "stream", "vram"],
        default="interactive",
        help="Which demo to run (default: interactive)",
    )
    args = parser.parse_args()

    demos = {
        "basic": demo_basic,
        "bytes": demo_bytes,
        "interactive": demo_interactive,
        "ollama": demo_ollama,
        "stream": demo_stream_audio,
        "vram": demo_vram_optimization
    }

    try:
        demos[args.demo]()
    except Exception:
        import traceback
        print("\n" + "!"*60)
        print("  CRITICAL ERROR IN DEMO")
        print("!"*60)
        traceback.print_exc()
        sys.exit(1)
