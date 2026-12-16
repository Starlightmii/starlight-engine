# Why Moonlight sometimes answers instead of acting

ArchSTAR, 12 December 2026. This audit covers the observable request, routing,
tool, and result path. It is not a transcript of private model reasoning or an
inspection of competing products' private prompts. No hosted model was tested.

## What is actually connected

The active provider is the local llama.cpp endpoint with the discovered model
ID moonlight-lfm3-1.7b, 12,288 tokens of context, one slot, native tools enabled,
and LFM3 QAD Q4_0 with DSpark. The current voice configuration has reasoning off,
stream UI on, and prediction off. The server's 32-token thinking cap matters
only when the request enables thinking. This is not an unlinked model. DSpark
can speed up inference; it does not add a better plan, an internet source, or a
tool that Starlight hasn't implemented.

## Turn anatomy and observed failures

1. Audio/typed request → voice loop → owner and mode checks. ASR can lose a
   qualifier; typed tests bypass that risk and do not test speaker audio.
2. universal.py builds a large shared persona and instruction prompt. Generic
   calls see most of the catalog. It selects a provider and counts tokens
   before model rounds; some server variants require multiple tokenizer calls.
3. provider.py uses a non-streaming OpenAI-compatible chat request for tool
   turns. The model must return a native tool-call object, not markup printed
   in the message. A scope guard and argument validator decide what can run.
4. Tools execute and return observed receipts. A supplied URL is not proof of
   reading, writing a file is not proof the code executes, and opening YouTube
   is not evidence that a track plays. The turn loop may repair and retry,
   then summarize or expose a clear failure.
5. The voice loop yields a complete universal answer from this path. The UI
   streaming toggle does not make the provider stream those tool turns. The
   existing first-LLM-token label can therefore count time to the first
   available assistant text, not raw model time to first token.

| Observation | Evidence | Diagnosis |
|---|---|---|
| Internet speed opened a web page | User's prior result; exact question now returned a timed local transfer, no browser. | Missing specialized measurement was a harness gap, not a math or reasoning problem. |
| Browser and playback prompt printed literal tool markup | Real /chat reply contained an XML-like browser instruction and no browser action; small after-fix selection probes did return native calls. | Native path works for simple prompts, but a malformed request and fallback could turn the wrong output channel into chat text. |
| Some LFM file/terminal failures weren't repaired | Provider discovered llama_cpp=true and native_tools=true, but bundled=false. Repair and contract checking incorrectly depended on bundled. | A packaging flag disabled repair for a fully linked local model. |
| Cross-language music mistake | LFM picked a Magahi song from a mixed India chart. The corrected live pipeline rejected regional language metadata; LFM chose a Hindi film song and the script verified background playback. | Model knowledge and grounding both matter. A language check must occur before audio is started. |

Patched the bundled gate for discovered capable local llama.cpp providers and
blocked literal model tool markup in finalization. This does not execute raw
markup or broaden shell permissions. The actual workspace result remains the
basis for reporting success.

## Matched, no-side-effect checks

Same live LFM, fixed prompt and seed per case, same temperature, one slot and
context. Six first-step decisions: speed, Wikipedia, Python clock, background
playback, JSON file, and VLC installation check. Tools were **not** run in
this comparison. Both modes picked the correct first valid tool in 6/6;
median request-to-structured-response was 295 ms thinking off vs 524 ms
thinking on. This small result does not predict difficult multi-step work or
mic-to-speaker speed. It does argue against enabling thinking for every turn.

A separate speed/browser/file probe got 3/3 first-call choices with each of
broad catalog, narrow catalog, and constrained named-tool mode. Narrowing
remains worth testing on harder workflows and smaller inputs; this simple
probe does not show an accuracy benefit. The active tokenizer did measure
2,283 input tokens with the full catalog versus 778 with only the browser
tool on the same simple page request (about 66% fewer input tokens). This
is an input-size comparison, not a measured reduction in task latency.

Raw receipts: reports/starlight-thinking-tool-audit-20261212.json and
reports/starlight-tool-link-audit-20261212.json.

## What the larger assistants do differently, publicly documented

- Gemini Live offers typed function calls and controls when tool results
  interrupt or enter the voice session. See https://ai.google.dev/gemini-api/docs/live-api/tools .
- Claude's strict tool use constrains the argument schema, and Claude Code
  documents a gather/act/verify loop with permissions and checkpoints. See
  https://platform.claude.com/docs/en/agents-and-tools/tool-use/strict-tool-use and
  https://code.claude.com/docs/en/how-claude-code-works .
- Codex's agent harness manages conversation state, streamed events, explicit
  tool execution, and context compaction; the model is only one component. See
  https://openai.com/index/unrolling-the-codex-agent-loop/ and
  https://developers.openai.com/api/docs/guides/agents-api/architecture .
- llama.cpp's native tool interpretation depends on the model/template pair,
  not merely exposing an OpenAI-compatible route. See
  https://github.com/ggml-org/llama.cpp/blob/master/docs/function-calling.md .

## Recommended engineering order

1. Keep live diagnostics deterministic and reserve LFM for interpretation and
   decisions. It need not spend tokens deciding whether a browser can take a
   measurement. Keep the current 6 GB GPU budget and speech stack.
2. Add a trace card to F9: route and model ID, thinking requested, valid call
   vs malformed, tool result/approval, postcondition, retry, stop reason, and
   separately timed first spoken audio. No reasoning content or API secrets.
3. Split the large system prompt into a short core plus task-specific tools.
   Keep prior dialogue and external page snippets as data. Evaluate smaller
   catalogs and constrained output on difficult workflows, not just examples.
4. Stream verified progress and cancellation while a tool runs. Maintain
   checkpoints so the same state-changing action is never replayed to regain
   context; only retry when evidence shows it is safe and needed.
5. Route complex tasks to measured, bounded thinking or a stronger optional
   model; do not globally set max thinking. Compare across real outputs:
   correct tool plus arguments, file syntax/run and expected contents, source
   relevance, and playback state, not whether the reply sounds confident.
