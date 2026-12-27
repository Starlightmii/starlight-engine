# Assistant self-control

The live path is VAD -> streaming ASR -> final-transcript control gate ->
local LLM and scoped tools -> TTS. Speech sleep is NOT hardware mic mute.
An explicit mute/sleep command ("mute yourself", "sleep", "go to sleep",
"keep quiet", "good night", and similar full transcript phrases) stops
queued voice playback and puts both personas into a persistent shared
sleep state. Explicit commands are deterministic in voice and typed chat
before inference, memory, tools or conversation history, in both awake and
asleep states. VAD/ASR stay available for wake commands. Other final
speech while asleep is discarded. Wake requests can name Moonlight or Zero
Two, including "wake up Moonlight", "Moonlight wake up", "Zero Two wake up
darling", "unmute yourself", and wake greetings such as "good morning".
While awake, a greeting like "good morning" remains ordinary conversation.
ASR spelling variants of both persona names are accepted. Negated, quoted,
explanatory and unrelated mentions do not act as commands. Typing a wake
or sleep request also works. A hard UI microphone mute or disabled VAD
prevents spoken wake; use the UI or type the wake request.

Notes: "save a note that ...", "remember that ...", "show my notes".
Temporary working memory: "remember for now ...", "remember for 15 minutes
that ...", "show temporary memories". Default lifetime 1 hour, allowed
1 minute to 24 hours. Both personas use the same local file:
~/.local/state/starlight/assistant/state.json (XDG_STATE_HOME supported).
The file is atomically replaced with private permissions; corrupt state
fails closed. Expired entries are excluded from retrieval and pruned on
subsequent writes. This is logical expiry, not guaranteed secure erasure
from diagnostic logs or backups. Explicit temporary saves and matched
temporary-context turns skip permanent conversation-history writes.

F1 and the global header show sleep, wake listening, current task, tool
events, failures and pending approvals. F7 displays note/working counts.
No model-generated persistent code, arbitrary shell authorization, or
new cloud dependency is used. Local owner routing is not biometric
speaker authentication. As with normal direct-listening mode, audible
speech near the microphone can be transcribed; sleep is not a privacy
microphone-off mode. Existing ASR service debug logging may still retain
text. An in-flight read or model call may finish at its next safe
boundary, but old tasks do not continue tool rounds after a sleep/wake
epoch change.
