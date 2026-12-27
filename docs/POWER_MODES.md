# Power, wake lock and session voices

Press **F11** in `starlight ui` to see the current mode, each engine's
readiness, GPU memory usage and the age of the reading. Opening this
panel only checks status. Use Tab and Enter or click to preview a preset
or a single engine change. **Apply** sends the change once. Esc or F11
closes the panel and discards an unapplied selection. Press R outside
the phrase field to refresh. If an operation is unconfirmed, check the
new reading before trying it again.

Wake lock has its own controls. Enter in the masked phrase field or the
**Lock** button activates it immediately. **Unlock** works with a muted
microphone. Anyone who can say the phrase or use the panel can unlock
the assistant.

Open `starlight ui` and use the input bar on F1 or F2. Type `/power` to check actual service state, the keyword listener, GPU memory and the active session style. A lock takes priority over ordinary chat, including a reply already in progress. You can still use `/unlock` and check status while a service is starting.

| Command | What stays available | How to return |
| --- | --- | --- |
| `/power boost` | Local recognition, model and synthesis. Wait for readiness and one generated warmup token. | Select another mode at any time. |
| `/power balanced` or `/power stt_off` | Text requests, local model and voice output. Recognition is stopped. | Say “Starlight wake up” or use `/power stt on`. |
| `/power save` | CPU coordinator, CPU keyword listener and text controls. All three local GPU services stop. | Say “Starlight wake up” or use `/power boost`. |
| `/power tts off` | Current settings for the other engines. | Use `/power tts on`. Substitute `llm` or `stt` to control those engines. |
| `/lock blue horizon` | Only the chosen phrase, status and manual unlock. | Say “blue horizon” by itself, or use `/unlock`. |

While full recognition is active, try “Please switch to power save mode”, “Please turn off speech recognition”, “Turn on boost mode”, or “Don't move or say anything until I say blue horizon”. A whole request is matched locally before inference. Speaking “speech recognition” can work better than spelling out STT. Once recognition is off, the small listener recognizes “Starlight wake up”, “Moonlight wake up” or “Zero Two wake up” for Boost. Use typed controls for other requests. With the microphone muted, use the UI or local API. No power or lock change unmutes the microphone.

## What the displays mean

- The coordinator stays alive. Stopping a component waits for the user service to exit. The engine compares service processes with `nvidia-smi` and reports both device usage and the portion held by the managed processes. Graphics, other programs and driver reservations can remain.
- `custom` indicates an individual combination outside the three presets. `partial` means a service, clean shutdown, warmup or measurement could not be verified. F6 and `/power` provide details. A cold model reload may take a minute or more.
- The bundled ASR service on port 8780 is `starlight-asr.service`. The older local backend uses `parakeet-asr.service`. The configured local backend determines which unit Starlight owns. Custom or remote recognition endpoints do not authorize local service changes.
- With the local model off, owner text can use an already configured OmniRoute gateway on loopback port 20128 in OmniRoute or Both mode. Only the current request and style are provided, without tools or saved conversation. The gateway may forward the text to an external provider. A local-only configuration or unavailable gateway produces a short notice.
- Ordinary [speech sleep](ASSISTANT_SELF_CONTROL.md) preserves recognition for its usual wake commands. Wake lock silences output and blocks tool dispatch. Power Save unloads models. Unlocking restores the previous power state by default, so unlocking in Power Save still leaves a separate wake step for Boost. A wake cue and a single short spoken acknowledgement are used when the corresponding outputs are available.

## Choosing a phrase and a voice

Pick a distinctive English phrase of several words, up to 240 characters. Say it clearly with a pause before and after. Custom phrases are tokenized locally when you lock. There is a three-second cooldown to prevent repeated activations. Someone else saying the phrase can unlock the assistant. The feature controls Starlight only. It does not authenticate the speaker, lock your desktop, or undo actions previously dispatched to another program.

With a missing model or unsupported tokens, a healthy local recognizer can match the normalized final phrase. If both paths are unavailable, the lock remains active and manual unlock stays available. The phrase must be stored locally while locked for recovery after a restart. Avoid passwords. The owner-only `wake_lock.json` file is cleared of the phrase on unlock. Public control status excludes it. Alarms that fire during lock remain recorded and silent.

| Session command | Effect |
| --- | --- |
| `/persona jarvis` | Calm, concise J.A.R.V.I.S. delivery over the selected physical voice |
| `/persona cat` | Playful delivery with a local cue when audio is enabled |
| `/persona cat off` | Return to the prior session style |
| `/persona mi` or `/persona default` | Select Mi or clear the temporary override |

“Switch to Jarvis mode” and “Act like a cat” also work. Style presets leave the saved voice preference alone. Use F2's `/persona zero_two` or `/persona moonlight` for the existing saved voice selection. A session style ends when the voice service restarts.

## Setup on a local Linux installation

Run the installer from the repository root using the voice environment. It checks the mounted data volume, downloads the [English 3.3M keyword model](https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html), verifies its archive digest and installs the CPU packages. It also installs user-service start conditions so a watchdog cannot restart an intentionally paused component.

```sh
/opt/starlight-venvs/moonlight-v2/bin/python3 scripts/install_power_modes.py \
    --volume "/run/media/starlight/Data Storage"
```

Choose a separate mounted volume for another computer. The installation keeps the archive and model under `Models/sherpa-kws/` on that volume and links it under `~/.local/state/starlight/models/sherpa-kws`. The archive includes additional example recordings and model variants. The keyword model uses CPU execution with two threads. `STARLIGHT_KWS_BOOST` and `STARLIGHT_KWS_THRESHOLD` default to 1.5 and 0.35. Test any changes with both similar phrases and unrelated speech.

The installer uses `systemctl --user daemon-reload`. It leaves active units and timers alone. After upgrading a running coordinator, restart it once while idle to load the Python code. Power changes then work without a restart. `power_mode.json` and `wake_lock.json` live under `$XDG_STATE_HOME/starlight`, which defaults to `~/.local/state/starlight`. Missing or broken model files never require clearing these settings.

## HUD and keybind integration

The local control service listens on `127.0.0.1:8760`. Run the following from the repository root to inspect status.

```sh
PYTHONPATH=engines/voice /opt/starlight-venvs/moonlight-v2/bin/python3 -c \
 'import runtime_control as c; print(c.get_json("/power/status"))'
```

| Method and path | Request body |
| --- | --- |
| `GET /power/status` | No body. Check `ok`, `mode`, `requested_mode`, `components`, `gpu`, `wake_lock`, `persona` and `errors`. |
| `POST /power/mode` | `{"mode":"balanced"}` or `{"component":"stt","enabled":false}` |
| `POST /power/lock` | `{"phrase":"blue horizon"}` |
| `POST /power/unlock` | `{}` or `{"restore":false,"audible":false}` |

Use `runtime_control.post_power(path, body)` for each change. The helper gets a fresh nonce from `/permissions` and sends one request with `X-Starlight-Control`. Avoid placing a personal phrase directly in shell history. On timeout, read status before attempting another change. The two pairs `before_mib` / `after_mib` and `starlight_before_mib` / `starlight_after_mib` distinguish whole-device usage from managed usage. An unavailable measurement is unknown.

For a failed Boost, inspect F6 and the journal for the affected unit. The local ASR loader normally reads a supported flat checkpoint directly to avoid a multi-gigabyte temporary copy. `STARLIGHT_ASR_DIRECT_RESTORE=0` selects NeMo's standard loader on the next ASR start. Keep enough free disk space for its temporary files.
