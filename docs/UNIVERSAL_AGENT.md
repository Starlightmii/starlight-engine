# Universal Starlight agent

Both personas share one native OpenAI-compatible chat-completions loop.
Awake spoken and typed requests go to the selected model with tools, except
explicit final-transcript self-control and owner memory commands, which the
deterministic control gate handles before inference. The model chooses tool
calls, receives their real results and continues until it can answer,
requests host approval, or reaches a bounded limit. Normal conversation does
not use hardcoded sentence classifiers, direct arithmetic answers or the old
intent router. The asleep wake listener stays local and deterministic, and
hardware microphone mute remains a separate control.

## Configure a model

    starlight provider configure local
    starlight provider configure cloud
    starlight provider test local
    starlight provider test cloud
    starlight provider status

The configuration command asks for an OpenAI-compatible base URL, model
name and an optional API key using hidden terminal input. Loopback HTTP
or HTTPS is supported. Non-loopback endpoints require HTTPS. Keys are
paired to the exact configured base and kept in an owner-only config file;
never pass keys in speech or chat. F5 selects the provider and edits
endpoints/model names. Mode local never falls back to a cloud model.
Mode omni (cloud) uses the configured endpoint only. Legacy both mode
allows cloud-primary -> local fallback before tools, or in Full host mode after passive observations only. The same task, tool receipts and read versions survive the handoff; an attempted effectful operation ends that eligibility.

The built-in MiniCPM5-2B stays on the existing local llama.cpp service.
Native reasoning is enabled according to the existing reasoning setting.
External providers must implement OpenAI-compatible chat completions and
native function calls. Provider-specific reasoning controls and structured
response-format support vary. The current implementation buffers the
final answer before speech; it does not stream unverified reasoning.

## Tools and permissions

The model sees a compact catalog: assistant sleep/status, memory, clock,
calculator, system health, list/read/create/edit files, terminal, host
command proposal, managed browser. File and terminal tools are confined
to the dedicated agent workspace (~/.local/share/starlight/agent-workspace,
or XDG_DATA_HOME equivalent). Bubblewrap is required for terminal
execution: host home, credentials, session sockets and network are
excluded. Use the workspace for disposable agent work, not important
unsaved files. Host commands require human review with the existing
starlight desktop pending/approve interface. Root commands remain manual.
No passwordless sudo or root voice service is installed.

Selecting a cloud provider sends the current request and requested tool
results to that endpoint. The universal loop does not automatically inject
local conversation history into cloud requests. Do not request retrieval
of confidential files or notes with a provider you do not trust.

F1/F2/header use real activity events for reasoning and tool execution.
F5 shows configured provider/model and key presence, not key contents.
First-run setup allows local or cloud selection without requiring the
bundled local model for the cloud path. Install bubblewrap and the managed
browser dependencies for their corresponding tools.

Manual rollback of agent behavior: write legacy to
~/.local/state/starlight/agent-mode; universal selects the new path.
This is a migration escape hatch, not a fallback triggered by chat text.


## General-purpose tools and recovery

Native model calls select installed graphical applications via launch_app
and find_apps. System desktop registrations are resolved at runtime. The
launcher uses a separate user scope and checks Hyprland for a mapped
window; other compositors may only provide launch-request confirmation.
An existing application window is focused rather than duplicated.

The workspace shell can run multi-step Bash or Python programs and the
model can write, test, edit and reuse its own helper scripts. These
scripts are ordinary workspace files, not new privileged runtime plugins.
The voice service itself, its tool permissions and its prompt are not
self-modifiable by workspace scripts.

For work outside the workspace the host_command tool can propose a
complete shell program for interactive review. Review and confirm with:

    starlight desktop pending
    starlight desktop approve ID
    starlight desktop status ID

A human must approve the exact script. It runs outside the sandbox as
the ordinary account with no_new_privs; automatic root access is not
enabled. A recent exit-status receipt can be retrieved by host_command
using approval_id. The receipt contains no raw command output.
The command's own exit code does not prove every intended effect;
inspect and verify important changes.

The model-driven loop allows up to 12 rounds and 20 tool requests, with
a reserved finalization budget and bounded elapsed time. Repeated identical
operations reuse results instead of executing again. Context pressure or
incomplete responses lead to a separate no-tools summarization step,
retaining verified results. Partial completions and actual tool errors
appear in the activity feed. Brief progress speech is emitted between
rounds on longer tasks, separately from the final response and memory.
Barge-in and sleep are checked at model/tool boundaries; an in-flight
blocking operation can finish before cancellation is observed.


## Desktop observation and close

Ask “Which apps have windows open?” in local mode for a live Hyprland
snapshot. It reads application classes and workspace numbers when called.
Ask “Close Clocks” to send a normal close request to one matched window.
The app can prompt to save changes. Ambiguous names or multiple matching
windows require the user to resolve the target. The tool checks that the
target window disappeared before reporting success.

## Release direction

Make `starlight ui` the default voice and task interface. Treat the
local models, task tools, and persona checkpoints as separately
replaceable components. Score every release on microphone-to-first-audio
latency, app and workspace task completion, recovery from interruption,
and an install on a clean supported Linux desktop.

The current fast default is suited to everyday conversation and direct
tool calls. Longer tasks can use extended reasoning from F5. Keep
separate latency measurements for a warm voice and a cold persona switch.
Expand desktop support through compositor adapters and explicit
screen-sharing sessions. Ship a self-contained installer after it can
verify pinned dependencies, model checksums and redistributable voice
assets on the supported GPU profile.

## Live desktop events

Use Ctrl+P in `starlight ui` and choose **Start desktop observation**,
or run `starlight desktop observe on`. The dashboard shows Hyprland
window opens and closes and numbered workspace changes as they happen.
In local model mode, ask “What changed on my desktop?” to read the
recent events. The model acts when you give it a task.

The observation buffer holds up to 16 events in memory. It records app
classes and workspace numbers. Stop observation with Ctrl+P or
`starlight desktop observe off` to clear the buffer. Screen pixels, window
titles, clipboard contents and keystrokes are outside this adapter.

## Desktop access in F5

Desktop permissions offers **Ask every time**, **Allow this conversation**
and **Full desktop access**. Ask mode creates a terminal review for each
native window, browser or media action. The conversation grant expires
after thirty minutes. Full desktop access runs those actions directly.
Use `starlight desktop access status` to check the current selection.

The agent uses its Bash workspace to write and run helper tools and tests.
For arbitrary host commands, review the exact proposed script through
`starlight desktop pending` and `starlight desktop approve ID`. Opening a
link reports that the desktop received the request. The default music backend is YouTube, including unspecified music requests.
The optional radio backend is used only when the model requests it explicitly.
The playback tool checks the media session before reporting playback. If
startup fails, it opens the requested source in the browser and reports
unconfirmed playback rather than substituting another source.


## Public web and media tools

The universal agent does not dispatch YouTube or music requests by matching
phrases. The selected language model receives the current user request and
native tool schemas. It chooses open_web for visible website navigation,
play_media for starting media, and media for controlling playback. Preserve
the named source and browser in tool arguments.

YouTube can resume an existing matching browser media session. For a named
track it tries public yt-dlp search and a bounded ordinary public results
page; no API key, account cookie export, private API, or sign-in bypass is
used. If a video cannot be resolved, it opens search results on YouTube
rather than substituting another source. Network access, consent pages,
browser autoplay restrictions, and missing MPRIS metadata can prevent
confirmed playback. A link handoff is not proof of playing audio.

The dashboard labels the source in playback tool events. The chat result
includes the real tool's status and playback verification. Media controls
prefer the last verified browser player. The model receives a short-lived
local desktop task receipt for follow-ups; it is not persisted in the
conversation archive or injected into cloud requests. Workspace reads are
invalidated after edits; identical side effects remain deduplicated within
a turn unless a workspace edit justifies rerunning a test command.

## Automatic local model discovery

In F5 Settings, set **Local API base URL** to the llama.cpp server's
OpenAI-compatible base, for example `http://127.0.0.1:8081/v1`.
Leave **Local model selection** at `auto`. Starlight queries that URL's
`/models` catalog and the server's optional `/props` metadata. The
single advertised model is used automatically, regardless of its previous
alias; a GGUF filename change is also reflected when llama.cpp reports it.
For a multi-model server, auto uses its advertised active alias when
available, or asks for an explicit ID. Select an exact advertised ID in
F5 in that case. Changing the endpoint resets the selection to auto.

The provider is frozen for each turn and freshly discovered for the
next turn. Dashboard and F5 model readouts refresh on the shared stats
poller with a three-second discovery cache. The engine displays the
actual model ID, GGUF name when available, server-reported runtime context,
and advertised native tool support. Unknown metadata remains unknown;
unreachable endpoints are not reported as ready. No weights are downloaded
or loaded automatically by discovery. The bundled model's VRAM governor
does not manage a custom model or external endpoint.

Keys remain bound to the configured base and are never displayed.
Non-loopback HTTP endpoints require HTTPS, as with the existing provider
policy. An existing UI process must be reopened once to load updated UI
code; subsequent model changes require no UI or voice-engine restart.

### Model picker and shared transport

F5's Local model selection opens a keyboard-selectable list of advertised
IDs, including automatic selection. If the catalog cannot be obtained,
the field can still accept a manually entered ID. The settings panel
separately reports runtime context, training context and quantization.

The universal agent, compatibility streaming, formatted responses, and
legacy tool follow-ups all resolve the same endpoint-bound provider.
Each turn keeps its model ID and credential; the next turn rediscovers
the server. An explicit different llama.cpp response model ID interrupts
the turn rather than accepting unexpected new tool actions. This is not
a guarantee against a server replacing weights under the same alias
while a request is in progress. Complete the current turn before
switching model weights whenever possible.

Active task telemetry identifies the provider actually selected for the
turn, separately from the currently advertised model. Only explicitly
selected both mode permits a cloud-to-local fallback.
