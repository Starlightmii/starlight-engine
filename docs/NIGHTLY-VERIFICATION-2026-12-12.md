# Starlight Engine: nightly verification

This run used ArchSTAR with the existing MiniCPM5-2B, Parakeet Unified EN,
and GSV-Lite pipeline. No TTS weights were changed. Only the voice-loop user
service was restarted after it was idle; LLM, ASR, and TTS kept their PIDs.

## Open it

- Terminal: run `starlight ui`. Press **F9** for Agent Activity Console.
- Web: from this directory run `npm run hud:dev` and open
  [Mission Control](http://127.0.0.1:5199). Use `?view=holo` for the original
  3D dashboard. The default page does not load WebGL.
- Custom audio profiles and training setup: [Custom Voice Studio](CUSTOM-VOICE-STUDIO.md).
- Resource and backend recommendations: [Hardware doctor](HARDWARE-DOCTOR.md).

## What was verified

| Scope | Evidence |
| --- | --- |
| Core regression | 457 passed, 24 skipped in the integrated run including hardware-doctor fixtures and F9 activity-console tests. |
| Actual local actions | Eight isolated model workflows passed: build, edit, test, read, calculate, app lookup, system status, chat. A separate recovery case used the actual model to diagnose a failed assertion, edit the script, and re-run the original assertion successfully. No host commands were approved. |
| Post-restart HTTP | Moonlight used desktop lookup to verify VLC without launching it. Zero Two returned 56 for 7 × 8. Both turns were silent. |
| Real services, simulated audio | The existing Moonlight voice generated a WAV, Parakeet transcribed it, MiniCPM returned 12, and GSV-Lite generated a reply WAV with playback off. |
| Paced WebSocket audio | First partial 1.19 s after the first frame in two runs; 0.03–0.38 s from commit to final; zero dropped frames in the instrumented run. One run lost the trailing optional instruction but retained the actual question. In a later two-prompt batch/stream comparison, both modes retained the final instruction while streaming reached its first partial in about 1.35 s and committed in 35 ms, with zero drops reported. These are synthetic timings, not microphone-to-speaker readings. |
| Terminal UI | 10 focused activity/realtime tests and 17 broader interaction tests passed. A paused console now updates connectivity without replacing the frozen task list. A live headless run connected to the real engine and verified F9, filters, pause/resume, and Escape. Ten baseline snapshot differences were reproducible without the new changes. |
| Web UI | Production build, Chromium interaction fixtures, and real browser-to-engine typed chat passed. Chromium also verified actual keyboard focus, multiline entry, blocked duplicate submissions and reconnect without replay. |
| Voice Studio | 55 TTS tests passed, including audio processing and isolated HTTP routing. No new voice was trained or auditioned on this machine. |
| Hardware doctor | 7 hardware/report fixtures passed, plus an actual ArchSTAR run. |

## Try it on ArchSTAR

In the UI, start with “Is VLC installed? Check without opening it.” For a model-driven
edit-test task, use a disposable workspace file and ask: “Write a Python function
that doubles a number, add an assertion for 9, and run it to verify the result.”
Use F9 to see the actual tool results; a requested launch is not proof of an open
window. Then try one real microphone turn to check your input and output devices.

The strict recovery receipt is in `reports/agent-recovery-strict-20261212.json`
(exit 1, verified edit, exit 0, 6.5 s). The varied silent speech results are
in `reports/voice-fidelity-varied-20261212.json`. At the 06:30 IST check,
engine, voice loop, ASR canary, local model, and original TTS endpoints were healthy.

## Reproduce the core checks

```bash
P=/opt/starlight-venvs/moonlight-v2/bin/python3
PYTHONPATH=engines/voice:engines:. "$P" -m pytest -q engines/voice/tests engines/tts/tests tests engines/voice/tui4/test_activity_console.py
"$P" scripts/eval_agent_workflows.py
"$P" scripts/eval_agent_workflows.py --case recover
"$P" scripts/smoke_silent_voice.py --stream
python3 scripts/hardware_doctor.py --json
```

The scripted checks do not test the physical microphone, audible playback or every
hardware backend. Custom voice training needs consented recordings, a trusted
trainer and more storage. ArchSTAR had about 5 GiB free and roughly 1 GiB of GPU
VRAM headroom during this run. Unrestricted host access was not enabled.
