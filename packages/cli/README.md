# Starlight CLI

The terminal CLI sends user requests to the same running voice engine and provider settings used by the HUD. Explicit administration commands remain separate from natural-language requests.

## Entry points

The per-user launcher installed by `scripts/install-launcher.sh` points to `bin/starlight`. The optional npm launcher can be installed from this checkout:

```bash
npm install -g ./packages/cli
```

Both launchers use the checkout's registered Python interpreter when available. `STARLIGHT_PYTHON` explicitly overrides it. Provision the engine and its services before starting the UI; installing a launcher does not download models.

## Requests and status

```bash
starlight --mute "make a Python program and open it"
starlight make a Python program and open it
starlight chat --json "show the current task status"
starlight -- "help me understand this code"
starlight status
starlight provider status --json
```

Put `--mute`, `--speak`, `--zero`, `--moonlight`, `--json`, or `--timeout SECONDS` before the message. `--` makes the remaining text a literal request even when its first word is a reserved command. Quote shell metacharacters in the usual way for your shell. The CLI sends the message as JSON and does not interpolate it into a shell command.

`chat` and `llm-chat` use the same selected provider. Status distinguishes the configured model for the next turn, the frozen model of a running task, the last observed request, and the last explicit connection test. If a gateway supplies a different response model, it is labelled separately as **Reported model**; the configured selection is preserved.

## Provider settings

| Command | Behavior |
| --- | --- |
| `starlight provider configure local` | Configure and select the local provider. |
| `starlight provider configure cloud` | Configure and select the cloud provider. |
| `starlight provider configure cloud --keep-mode` | Update cloud settings while preserving the selected mode. |
| `starlight provider use local` | Select the saved local configuration. |
| `starlight provider use cloud` | Select the saved cloud configuration. |
| `starlight provider use both` | Use cloud first, with local fallback before any tool runs. |
| `starlight provider key cloud` | Enter a credential through a hidden terminal prompt. |
| `starlight provider key cloud --clear` | Explicitly remove the saved cloud credential. |
| `starlight provider test local` | Run one bounded native-tool check against the saved local configuration. |
| `starlight provider test cloud` | Run one bounded native-tool check against the saved cloud configuration. |
| `starlight test llm` | Test the currently selected provider once; `both` tests the cloud primary. |
| `starlight test llm local` / `cloud` | Test the named provider without changing the selected mode. |

For noninteractive configuration, supply `--base-url` and/or `--model`. Omitted settings are preserved. An empty credential prompt preserves the saved credential; only `--clear` removes it. Credentials are not accepted as command-line arguments. Configuration changes do not automatically run a paid model request. An explicit provider test makes one request and executes no host tools.

## Interface and service commands

| Command | Behavior |
| --- | --- |
| `starlight up` | Start the existing Node launcher for the engine core and browser HUD. |
| `starlight hud` | Start the existing Node launcher for the development HUD. |
| `starlight ui` | Open the Textual dashboard. |
| `starlight cockpit [moonlight\|zero_two]` | Open the terminal cockpit. |
| `starlight voice status` | Show current provider and voice service status. |
| `starlight tts-say VOICE "TEXT"` | Request speech from the saved TTS endpoint and report its acknowledged outcome. |
| `starlight start SERVICE` / `stop SERVICE` / `restart SERVICE` | Manage a named service. |
| `starlight logs SERVICE` | Read service logs. |
| `starlight --help` | List the supported commands and arguments. |

`up` and `hud` have the same explicit meaning through either launcher. Help and invalid arguments do not start services or send model requests. Other hardware and pipeline diagnostics remain explicit commands listed in help.

## Completion and errors

The CLI reports the engine's verified outcome. Exit codes are `0` for a completed request, `1` for a failure or rejection, `2` for invalid usage, `3` for a partial/approval/unconfirmed task receipt, `4` for a lost or invalid POST response, and `130` for an interrupted wait. Provider tests return a nonzero status when the check fails. No model action or configuration POST is automatically replayed after a lost response.

The default runtime endpoint is `http://127.0.0.1:8760`. For an isolated local development instance, `STARLIGHT_VOICE_URL` may select another loopback endpoint. The provider URL and credential are managed by the engine's provider settings, not by the CLI transport URL.

The npm wrapper requires Node.js 18 or newer; the Python CLI requires Python 3.10 or newer plus the installed engine dependencies.

The speech command resolves the saved TTS endpoint for each invocation. A lost response is not retried. Only an explicit unsupported `/say` response permits a `/synthesize` alternative; local WAV playback is successful only when the audio player exits successfully. A server queue acknowledgement is labelled acceptance, not completed playback.
