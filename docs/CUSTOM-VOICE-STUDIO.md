# Custom Voice Studio

Starlight can stage consented recordings for local GPT-SoVITS fine-tuning and register a
finished voice with the existing GSV-TTS-Lite runtime. Moonlight and Zero Two retain their
current checkpoints and default startup behavior. No recordings are uploaded by the studio.
Import and activation are separate. This does not add a new assistant persona or replace
the MiniCPM model; it adds a voice ID that the local TTS API can address.

## Add a voice reference without training

If you want to try a reference first, import your own voice clip or a clip for
which you have explicit speaker permission. The new ID reuses a selected
installed model; it does not modify the original voice or train weights. A
reference-conditioned result can retain characteristics of the base voice and
does not guarantee a close match to your clip.

```sh
python3 -m engines.tts.voice_studio add-reference custom_aurora   --display Aurora --base-voice moonlight \
  --reference "$HOME/voice-recordings/reference.wav" \
  --ref-text "This is the exact transcript of my clean reference clip." \
  --ref-language en --speaker-consent
```

Use the deliberate preview flow in step 4 to test it. If you later train distinct
checkpoints, pick a separate ID such as custom_aurora_trained; the studio won't
overwrite a previously registered custom voice.

## 1. Prepare clean speech

Record your own voice or obtain explicit permission from the person being recorded.
Use one speaker, clean mono speech without music, and a transcript of exactly what was said.
Aim for many varied phrases, initially at least 60 seconds total. Keep training clips 1–15
seconds each and the inference reference 3–10 seconds. Keep the CSV and audio local.

```csv
file,text,language
intro.wav,"Good morning. The workspace is ready.",en
next.wav,"Let's try a different idea.",en
```

From the Starlight repository:

```sh
python3 -m engines.tts.voice_studio prepare custom_aurora \
  --audio-dir "$HOME/voice-recordings" --annotations "$HOME/voice-recordings/labels.csv" \
  --speaker-consent

python3 -m engines.tts.voice_studio train-plan custom_aurora \
  --checkout "$HOME/Projects/GPT-SoVITS-trainer" \
  --trainer-python "$HOME/Projects/GPT-SoVITS-trainer/.venv/bin/python"
```

FFmpeg normalizes the clips to mono 32 kHz PCM. The tool emits a private quality report
and an upstream-format `train.list`. The report checks duration and flags clipping;
it does not verify the transcript or detect every form of noise. The `train-plan`
command locates the relevant files and checks local prerequisites without touching a GPU.

## 2. Fine-tune in a separate environment

Follow the [upstream GPT-SoVITS setup and training guide](https://github.com/RVC-Boss/GPT-SoVITS#finetune-and-inference).
Install its trainer and required base assets in a **separate checkout and virtual environment**,
not in Starlight's inference environment. The studio guards against launching without 12 GiB
free disk, the expected training assets, and at least 60 seconds of recordings. Bigger jobs
can need more RAM, GPU memory and storage. Don't train on the same GPU while Starlight is
serving latency-sensitive work unless you have independently verified enough headroom.

```sh
python3 -m engines.tts.voice_studio train custom_aurora \
  --checkout "$HOME/Projects/GPT-SoVITS-trainer" \
  --trainer-python "$HOME/Projects/GPT-SoVITS-trainer/.venv/bin/python" \
  --port 9871 --launch
```

This launches the trusted upstream trainer's **main** UI at `http://127.0.0.1:9871`,
with Gradio sharing disabled. It does not start GPU training automatically.
Use its dataset-formatting, SoVITS and GPT fine-tune controls with the printed
annotation and audio paths. Choose **v2ProPlus** for compatibility with the existing
engine. Do not open upstream optional helper web UIs from this session: they are
separate subprocesses and this launcher's loopback override applies to the main UI only.

## 3. Register the trained voice

Export the two checkpoints you trained yourself using the
[GSV-Lite safetensors conversion helper](https://github.com/chinokikiss/GSV-TTS-Lite/blob/main/README_EN.md).
GSV-Lite uses two directories, one with `config.json` + `model.safetensors` and one
with `hps.json` + `model.safetensors`. Never convert arbitrary `.ckpt` or `.pth` files
from the internet: conversion uses the upstream PyTorch loader before it can write
safetensors. The studio does not deserialize either of those checkpoint formats.

```sh
python3 -m engines.tts.voice_studio register custom_aurora \
  --display Aurora --gpt "$HOME/voice-export/gpt" --sovits "$HOME/voice-export/sovits" \
  --reference "$HOME/voice-recordings/reference.wav" \
  --ref-text "This is the exact transcript of my clean reference clip." \
  --ref-language en --speaker-consent
python3 -m engines.tts.voice_studio list
python3 -m engines.tts.voice_studio verify custom_aurora
```

The current GSV-Lite prompt frontend accepts `en`, `zh` and `ja`. Other labels in
prepared training datasets feed the separate upstream trainer only. Import checks
the expected config and tensor bundle structure and records file hashes; structural
verification is **not** proof that the weights fit the architecture or sound good.

## 4. Test deliberately

The default private store is `$HOME/.local/share/starlight/voice-studio`. Set
`LITE_TTS_CUSTOM_VOICE_ROOT` on a Starlight Lite TTS process **you are starting
deliberately**, then call its local `/voices` and `/synthesize` endpoints:

```sh
export LITE_TTS_CUSTOM_VOICE_ROOT="$HOME/.local/share/starlight/voice-studio"
# Apply this environment to a deliberate, local-only GSV-Lite startup.
# Do not start a competing model server on the shared GPU.
curl -fsS http://127.0.0.1:9880/voices
curl -fsS http://127.0.0.1:9880/synthesize \
  -H 'Content-Type: application/json' \
  --data '{"voice":"custom_aurora","text":"This is an Aurora voice preview."}' \
  -o /tmp/starlight-aurora-preview.wav
```

No system service is restarted by the studio. The running service won't pick up
new profiles until a deliberate startup with the opt-in environment. Custom voices
use their own neutral reference, never Moonlight or Zero Two's emotion references.
This stage exposes the new profile to the local TTS API, not to the built-in persona
switcher. Return to the usual startup environment (without the opt-in variable) to
make only the built-in personas visible again.

## Verification

```sh
/opt/starlight-venvs/moonlight-v2/bin/python -m pytest -q engines/tts/tests/test_voice_studio.py
```

The tests use synthetic tones and tiny fixtures. They verify actual FFmpeg conversion,
consent and file checks, integrity verification, isolated registration, loopback WAV
routing with mocked inference, and the main trainer UI's loopback launch override with
a fixture. Real training needs a consented dataset, a configured upstream training
environment, and enough free disk. Those tests do not verify a real trained voice.
