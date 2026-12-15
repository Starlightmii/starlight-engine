# Live system access

Updated: 2026-12-13.

**Status:** the generic Full host core and local-browser/evaluate backend are installed live. The saved Python and HTML clock artifacts passed independent functional checks, and their final visible Kitty/Chrome delivery was verified. Recent-request memory also passed. The local model still failed a complex self-verification request, and the broad regression sweep was not all green; those limits remain explicit below. Final runtime evidence: [final live-state snapshot](../reports/live-system-access-20261213-1100/final-live-state.json).

## Permission choice and authority

Settings exposes two persistent choices:

| Choice | Stored value | Behavior |
| --- | --- | --- |
| Ask · review host actions | `ask` | Real host commands and visible terminal launches queue the exact command and working directory for an explicit owner decision. |
| Full system access · all approved | `system` | An authenticated owner task may use the general host tools immediately. The current preference is checked at dispatch. |

The preference is written atomically to `$XDG_STATE_HOME/starlight/desktop-access.json`, normally `~/.local/state/starlight/desktop-access.json`. Reading the preference is live; changing it does not itself require a restart. Historical `full` means **Full desktop access**, not Full system access; historical `conversation` remains readable without silently enlarging authority. The chooser offers only Ask and Full system.

Full applies to the authenticated owner regardless of model provider. Guest requests and unbound direct calls do not gain owner authority. Switching to Ask blocks new process starts and stdin writes; it does not automatically kill existing jobs. The owner can still inspect and stop an owned live process. Existing pending approvals are not executed merely because the preference changes.

Commands run with the current OS account's filesystem and network rights. Full does not grant root. The existing `setpriv --no-new-privs -- bash --noprofile --norc -c …` guard remains in place, so privilege gain through setuid/sudo may be unavailable. Automatic approval review rejected the proposed removal of `/usr/bin/setpriv --no-new-privs --` from `terminal.script_argv` during this session. That proposed change would remove the existing privilege-escalation guard; it was not applied. The exact reviewer prose/call ID was not retained, so no more specific rejection reason is asserted. The guard remains in place, real owner-account access is available, and unrestricted root access is not enabled.

Source: [access policy](../engines/voice/desktop/access.py), [command admission and decisions](../engines/voice/desktop/terminal.py).

## General core and actual host paths

The Full catalog has 12 tools: `list_files`, `read_file`, `write_file`, `edit_file`, `terminal`, `process`, `open_terminal`, `open_web`, `browser`, `memory`, `assistant`, and `task_state`.

| Tool group | Contract |
| --- | --- |
| File tools | Full accepts absolute host paths and `~`; relative paths use the real agent project folder. UTF-8 reads/edits are bounded to 256 KiB, returned text to 12,000 characters, and listings to 100 entries. Receipts include the actual path and SHA-256. |
| `terminal` | A short noninteractive command on the real host, with a 30-second foreground limit and no visible window or TTY. Returns actual stdout/output, exit status, environment and cwd. Ask queues it for review. |
| `process` | A managed host command with `start/status/input/output/stop/list`, a real job ID, optional cwd/deadline, and bounded polling. stdin is exact bytes through a pipe, not an implicit newline or desktop TTY. |
| `open_terminal` | The exact requested command in a visible Kitty terminal. A matching observed window proves launch; it does not prove that the program completed or behaves correctly. Its observer allows up to 30 seconds and retries transient unavailable window lists. |
| `open_web` / `browser` | Use `open_web` for a generated local HTML file or requested visible desktop browser, explicitly choosing `chrome`, `chromium`, `firefox` or `default` in the Full schema. Existing public-page behavior remains available; authenticated Full tasks also have local-page navigation and bounded JavaScript evaluation through the general browser backend. |
| Memory, assistant, task state | Existing owner context, assistant controls, and read-only task evidence. |

An explicit cwd resolves on the host, including absolute project directories. Commands can use installed programs and the host network, subject to OS permissions, connectivity and the retained guard. The agent folder is a default location, not a Full-mode filesystem boundary.

`write_file` creates new files atomically. Replacing an existing file requires its exact prior SHA-256. In Full mode, a successful, complete `read_file` actually delivered to the model records that hash for the canonical path **within the current request only**. Universal dispatch automatically adds it as `expected_sha256` to a subsequent write before duplicate-call comparison and execution. Thus a write that collided can be corrected after reading the file; the failed call is not silently replayed. Failed, incomplete or truncated reads do not supply automatic replacement authority, and hashes are not inferred from history or carried into later requests.

Verified host source-read results have a **16,000-character serialized JSON transport budget**; ordinary tool receipts retain the 2,800-character budget. This transport budget is separate from the helper's 256 KiB input bound and 12,000-character returned-content bound. Large or heavily escaped source can still be truncated in transport. The replacement grant is derived from the final delivered result, after serialization/truncation, so a helper's complete read cannot grant implicit overwrite if the model received only a truncated result.

Whole-file replacement supports empty source/replacement content and shares the same atomic machinery as `edit_file`. The latter still requires one exact occurrence for a targeted edit. Matching source hashes and current file versions are checked before commit; stale hashes, missing targets and writes without a required read hash do not replace user content. A deleted read target is not recreated. Ownership, mode and extended attributes are preserved; hard-linked files are rejected. Errors after a committed mutation remain explicitly uncertain, with a recovery path when another version was retained, rather than inviting an automatic retry.

Source: [generic dispatch and prompt](../engines/voice/brain/universal.py), [host file operations](../engines/voice/desktop/host_files.py), [commands and visible terminals](../engines/voice/desktop/programs.py).

### Browser preflight and execution evidence

A local HTML opening uses the exact existing artifact and requested browser. Missing, invalid or unreadable files, unsupported/missing browsers and an unavailable desktop produce structured preflight errors with `execution_started: false`, `launched: false` and `verified: false`. The model can correct the path, create the requested source or address the reported dependency before trying an appropriate action. A browser process creation failure is distinguished from an error after launch. Unexpected errors after launch remain uncertain; a nonzero browser launch receipt requests desktop inspection before another launch. A successful artifact receipt includes the source hash and observed window/page-title evidence; opening a browser alone is not proof that generated JavaScript works.

The visible-browser observer allows up to 30 seconds using a monotonic deadline. Chrome/Chromium uses `--new-window`, `--no-first-run` and `--no-default-browser-check`; Chromium's sandbox remains enabled. A missing initial window baseline cannot certify a new window, and the source hash is rechecked before a verified receipt. Kitty's observer uses the same 30-second bound, retries transient `None` window-list responses and preserves unexpected post-launch observer errors. Neither observer retries the launch merely because the evidence is late or uncertain.

Source: [local artifact preflight and launch](../engines/voice/desktop/artifacts.py), [visible terminal observation](../engines/voice/desktop/programs.py).

### Full local-browser/evaluate

The implemented Full `browser` backend supports `evaluate` for JavaScript expressions or zero-argument functions, with bounded JSON results and a short promise deadline. It supports HTTP(S), loopback and saved local HTML navigation in a separate Chrome automation profile. The saved focused evidence records [17 passing owner-browser cases](../reports/live-system-access-20261213-1100/owner-full-browser-final.xml) and [14 passing legacy managed-browser cases](../reports/live-system-access-20261213-1100/owner-full-browser-focused.xml). The latter file also contains two failures in the earlier owner subset; those are retained historically and addressed by the later 17-case run.

Generic dispatch grants the expanded path only when a current authenticated owner turn is opened and the effective access mode is `system`. It calls the browser backend with `full_system=True` and the actual agent workspace as `cwd`. Unbound calls and other access modes continue through the existing browser call without those additional arguments. Existing public-page behavior is not enlarged by changing the schema alone.

The Full `open_web` schema separately requires an explicit `browser` value: `chrome`, `chromium`, `firefox` or `default`. The model must use the requested browser and select `default` only when no particular browser was requested. Visible desktop opening and automation-page evaluation provide different evidence: the former must establish the requested visible page; the latter should test actual DOM values and time-dependent behavior of the saved artifact. Evaluation of the generated clock would need to compare both digital time and hand angles, rather than treating a loaded page as a functional pass.

A known preflight error with `execution_started: false` can be retried on a fresh model request after a successful operation has advanced the task state, such as opening a page before evaluating it. Without successful progress, the duplicate stays deduplicated; a failed open does not unlock it. Started or uncertain effects are never automatically replayed. [The 45-case policy/cache run](../reports/live-system-access-20261213-1100/preflight-progress-cache.xml) covers these distinctions. This fixes the retry-5 ordering problem in which evaluating before opening a page left a stale cached refusal after a successful open.

The final dispatch checkpoint is `brain/universal.py` SHA-256 `aaf3f1b79812413e92d8fe542e36d4a26d7f92f8e2a78d80e0c014f5fba78ab2`, also recorded by [the final engine delivery](../reports/live-system-access-20261213-1100/final-engine-delivery.json). Source: [generic dispatch/schema](../engines/voice/brain/universal.py), [browser adapter](../engines/voice/desktop/browser.py).

## Process lifetime, logs and replay

A process handle is scoped to its authenticated owner conversation. Only the current live handle authorizes input or signalling. A stored PID is evidence, never authority to control a later process. Status and saved output lookups first authorize the job through the scoped task ledger. No command is automatically replayed after an uncertain response or lost connection.

The supervisor drains output even after display/log limits, records exit code or signal, and distinguishes running, completed, cancelled, timed-out and incomplete-output outcomes. Polls wait at most two seconds; a process deadline is explicit, with zero meaning no deadline. Input receipts report accepted bytes so partial input is not blindly resent. Cancellation targets the owned live process group; a leader is not reaped before required group escalation. A confirmed stop satisfies the stop request while preserving the process's cancelled status. A descendant holding stdout after the leader exits is bounded and reported as incomplete.

Private process logs are under `~/.local/state/starlight/tasks/host-processes/` (or the corresponding XDG state directory). Each log retains at most 32 MiB; the response tail is 12,000 bytes. Cursor reads return bounded UTF-8 output. Completed logs are pruned opportunistically after seven days or when eligible completed logs exceed 256 MiB, oldest first. Active, unmarked, unsafe or unrelated files are not eligible. Missing retained output is reported as expired; durable receipts do not recreate it. There are at most 16 concurrent managed jobs; completed in-memory handles become eligible for eviction after ten minutes and the cache is bounded to 64.

Source: [host process supervisor](../engines/voice/brain/host_sessions.py), [task ledger](../engines/voice/brain/task_runtime.py).

## Custom code and continuity

The model authors ordinary source and uses general tools to save it, run syntax/noninteractive checks, inspect failures, repair the same work, and open the exact saved file when requested. Existing user files require a version-checked replacement after reading, an exact edit, or a model-chosen new filename. A custom clock request follows the same process as any other program: there is no active Full-mode clock route, source whitelist, installed-clock substitution, or task-specific wrapper.

Legacy program routing requires `STARLIGHT_LEGACY_PROGRAM_ROUTES=1` outside Full system mode. The generic workflow saves source first, runs a finite check, then uses `open_terminal` for a visible program or `process` for a long-lived command. A foreground timeout explicitly reports that the short command was stopped; it is not evidence that a window opened.

After a known failed operation, Full mode can offer up to two model-driven repair opportunities using the actual error. False completion prose is replaced by factual failure/partial receipts when the operation remains failed or a window is unverified. A limited foreground attempt without an explicit `expected_output` check can recover through the appropriate verified workflow; an ordinary failed check is not erased by unrelated success. A failed authoring write followed only by reading and opening an existing file cannot claim creation. Later successful authoring can repair that failure without reopening an already launched window. Post-commit or post-launch uncertainty still stops automatic continuation/replay. The default Full turn budget permits up to 40 rounds, 80 tool calls and 600 seconds.

The [saved pre-final health/config snapshot](../reports/live-system-access-20261213-1100/pre-final-live-health.json), recorded at 12:36:58 IST on 2026-12-13, identifies the local model as `moonlight-lfm3-1.7b`, displayed as `LFM3-1.7B-QAD-Q4_0`, with a configured **12,288-token context** and native tools enabled. It records effective `system` access, no approval requirement, health `ok` and zero active tasks at that moment. The context window and the agent's turn/tool/time budgets are separate limits. This snapshot establishes configuration and health at its recorded time, not successful generated-code behavior.

Action, error and approval turns retain the owner's request without copying private tool output into conversational history. Request timestamps preserve submission order. Recent-request context combines the archive and durable task goals, excluding acknowledgement-only messages such as “approved” from substantive task hints. History is quoted context, not a new execution grant.

Source: [memory continuity](../engines/voice/brain/memory.py), [voice turn recording](../engines/voice/voice_loop.py).

## Local permissions API

The HTTP contract in [main.py](../engines/voice/main.py) is:

- `GET /permissions`: effective mode/label/flags and a random per-process `control_token`.
- `GET /approvals`: exact pending records; requires `X-Starlight-Control`.
- `POST /approvals/decision`: `{item: exactDisplayedRecord, approve: boolean}`; requires the token and JSON. Exact records are consumed once; stale/replaced records cannot authorize a different command.
- `POST /config` with `execution_access: "ask" | "system"`: token-protected JSON mutation, validated before other config changes.
- `GET /config`: effective `execution_access`, without a token.

Protected requests require a loopback peer and Host, plus a loopback HTTP(S) Origin when present. CLI requests may omit Origin. Originless cross-site browser requests are rejected. Protected responses are `no-store`; preflights only allow the required local methods/headers. New control JSON bodies are bounded to 64 KiB. Action-capable `POST /chat` and `GET /tools?q=…` receive the same local request guard, without requiring the control nonce.

The [HUD server](../packages/hud/server.mjs) validates the incoming Host before proxying `/loop` HTTP/WebSocket routes, then preserves Origin while rewriting the upstream Host. The HUD holds its token in memory and does not retry a mutation after an uncertain response.

## Live delivery and retained limitations

The [acceptance/results report](../reports/live-system-access-20261213-1100/acceptance-results-final.md) preserves the complete sequence, hashes, receipts and limitations. The final deliverables are:

| Artifact | Exact saved source | Functional evidence |
| --- | --- | --- |
| Python terminal clock | `/home/starlight/.local/share/starlight/agent-workspace/terminal_clock_final.py`; 570 bytes; SHA-256 `9e64de801cfb8550c579c16f983bac5fb3023bf943049bdfc80a0b8cb2b63d86` | Syntax passed; a separate bounded PTY probe produced `12:44:52` and `12:44:53` one second apart, with no runtime traceback. |
| HTML clock | `/home/starlight/.local/share/starlight/agent-workspace/html_clock.html`; 2,132 bytes; SHA-256 `82baa19a5a2601c7ccc91248555518d76382157f6319eae8f5181e4e0991373f` | Independent sandboxed Chrome rendering advanced digital seconds `12:45:02` → `12:45:03`, with correct advancing hour/minute hand angles for the displayed time and no page/console errors. |

These function checks used the exact source hashes subsequently opened during final delivery. They do not erase earlier failed attempts:

| Attempt | Python evidence | HTML evidence |
| --- | --- | --- |
| Initial | Failed execution; completion prose nevertheless claimed success. | Partial/uncertain opening; no complete acceptance. |
| Retry 1 | Passed independent verification after read/edit/open. The saved 280-byte `clock.py` had SHA-256 `4ad033c776ce9db473d001b7187b89cf1d17593a889837ceb24f5f0c66394a86`, an actual mapped Kitty window and a Python child. A separate bounded probe showed advancing seconds. | Existing-file collision followed by read and a repeated unqualified write; deduplication suppressed the repeat. No changed file or verified Chrome launch. |
| Retry 2 | A newly written `python_clock.py` passed source, real-window/process and independent clock-function checks. | Hash-gated replacement produced a functioning artifact. The original agent/launch receipt remained partial; the actual Chrome window was verified later. Independent function and later observation do not retroactively change the original receipt. |
| Retry 3 | Original launch receipt stayed partial despite a later mapped Kitty window; no separate retry-3 function pass was established. | File creation and actual Chrome opening succeeded, but independent rendering showed literal `${h}`, `0:0` and unchanged hands. Opening succeeded; function failed. |
| Retry 4 | The original creation request timed out in a foreground command, failed to overwrite an existing file, then read/opened old `clock.py` without source mutation. The task reported completed; this is an authoring false success. A subsequent correction has 31 passing focused tests, followed by retry 5's newly created source. The correction does not convert retry 4 into an authoring pass. | A guided repair changed `html_clock.html` to 1,885 bytes, SHA-256 `cd37559babb71823f6490d4d3f1831beb415fd7a4e3cab9e81d0a6cb085b894b`. Digital seconds and the minute hand advanced, but the hour hand remained 0 degrees when approximately 14.35 degrees was expected. The task stayed partial, visible Chrome reload was unverified, and no matching visible Chrome window remained in the independent verifier's before/after observations. |
| Retry 5 | Created the new 570-byte final Python file and obtained a verified original Kitty launch. Independent source/syntax/PTY function checks passed, although the original Kitty window was no longer mapped when the independent verifier checked; its overall visible-verification flag therefore remained false. | Repaired the exact 2,132-byte final HTML source. Independent digital/hand-angle checks passed and the original Chrome launch receipt was verified, but that window was no longer mapped during the independent check. The model workflow itself stayed partial after evaluating before opening a page and reusing a stale preflight failure; the generic cache fix followed. |

Sources: [retry-1 Python](../reports/live-system-access-20261213-1100/python-live-verification-retry-1.json), [retry-1 HTML](../reports/live-system-access-20261213-1100/html-live-verification-retry-1.json), [retry-2 Python](../reports/live-system-access-20261213-1100/python-live-verification-retry-2.json), [retry-2 HTML](../reports/live-system-access-20261213-1100/html-live-verification-retry-2.json), [retry-3 request](../reports/live-system-access-20261213-1100/live-acceptance-retry-3.json), [retry-3 HTML](../reports/live-system-access-20261213-1100/html-live-verification-retry-3.json), [retry-4 request](../reports/live-system-access-20261213-1100/live-acceptance-retry-4.json), [retry-4 HTML](../reports/live-system-access-20261213-1100/html-live-verification-retry-4.json).

Retry 4's HTML prompt included explicit feedback about the observed bugs, so its result is a guided repair, not an unassisted replay. The independent renderer checked the exact saved source using a fresh profile with Chromium's sandbox enabled; it did not refresh or navigate a visible user window. Functional probing and visible-page verification remain separate requirements.

Host verification job `5233ceb8bf95`, created by HTML task `e33e766d38bb`, was stopped through cleanup task `8a01c12c32df`. The [scoped metadata audit](../reports/live-system-access-20261213-1100/retry-4-process-cleanup-audit.json) found that single job cancelled, its cleanup receipt `running: false`, and no additional running/stopping job for either task. That audit did not signal saved PIDs or inspect command logs.

[The retry-5 request record](../reports/live-system-access-20261213-1100/live-acceptance-retry-5.json), [exact Python production receipt](../reports/live-system-access-20261213-1100/terminal-clock-final-production-receipt.json), [Python function/visibility check](../reports/live-system-access-20261213-1100/terminal-clock-final-verification.json) and [HTML function/visibility check](../reports/live-system-access-20261213-1100/html-live-verification-retry-5.json) keep creation, function and window evidence separate. The Python probe recorded a cleanup traceback when deliberately stopped, distinct from its runtime check; it did not report a runtime traceback.

The original retry-5 Chrome scopes emitted resource accounting about 66 seconds after launch, and no matching clock window was later observed. [The scoped lifecycle audit](../reports/live-system-access-20261213-1100/chrome-scope-lifecycle-audit-retry-5.json) found no recorded stop requester, crash signal or OOM cause. The unloaded scopes' default `Result=success` is not retained exit evidence. User closure is possible but not established, and the cause remains unknown.

### Final visible delivery and memory

After the browser/cache corrections, [the final engine-delivery record](../reports/live-system-access-20261213-1100/final-engine-delivery.json) shows the Python open request completed in 4.802 seconds elapsed, with one tool call and no errors, opening Kitty PID `23873`, class `starlight-program-0549dc325875`. The subsequent memory request completed in 0.102 seconds elapsed with zero tools and recalled the exact preceding Python request.

[The final HTML desktop delivery](../reports/live-system-access-20261213-1100/final-html-desktop-delivery.json) then completed with one `open_web` call, no errors and a 3.857-second response latency, opening Chrome PID `64385` on the exact final HTML hash. Its after-observation contains **both the mapped Kitty and Chrome clock windows**. The two delivery records preserve the artifact source hashes and restore the temporary test configuration. The [final read-only live snapshot](../reports/live-system-access-20261213-1100/final-live-state.json), at **12:50:26 IST on 2026-12-13**, again found both mapped windows and the same source hashes. It identified a real `/usr/bin/python3.14` descendant, PID `24033`, under the verified Kitty, with the exact `terminal_clock_final.py` path in its arguments. It confirmed Chrome's actual executable and mapped window, but `requested_file_url_in_argv` was false: the process arguments did not independently prove the page URL. The exact HTML URI/hash comes from the completed launch receipt, and functional DOM evidence comes from the separate renderer check.

That snapshot reports the voice service active with zero restarts, health `ok`/running, zero active tasks, matching Full mode at the engine and HUD, HUD HTTP 200 and zero pending approvals. Configuration was restored to mic unmuted, speech and reasoning enabled, local mode, listen-all enabled, persona `moonlight` and voice loop enabled. An initial read-only approvals lookup without its required nonce was correctly rejected with 403; the follow-up used the documented header and saved no token. This was an observed request-guard response, not an unresolved API failure.

The complex model-led HTML self-verification task remains `partial`: it submitted invalid JavaScript, received a `SyntaxError`, then repeated the request and reused its result. The engine retained that failure instead of claiming success. Independent function verification and the later explicit desktop-open request established the practical delivery; they are not evidence that this small local model can reliably plan and verify every complex task autonomously.

### Test evidence and outstanding regression limits

Saved focused runs include [43 browser cases](../reports/live-system-access-20261213-1100/cold-browser-observation.xml), [88 host/core cases](../reports/live-system-access-20261213-1100/host-read-budget-final.xml), [29 host-launch cases](../reports/live-system-access-20261213-1100/kitty-observation-final.xml), the later [31 authoring-finalization cases](../reports/live-system-access-20261213-1100/authoring-finalization.xml), [32 host-file cases](../reports/live-system-access-20261213-1100/host-file-rewrite-tests.xml), [107 generic-recovery cases](../reports/live-system-access-20261213-1100/generic-foreground-recovery-tests.xml), [26 process cases](../reports/live-system-access-20261213-1100/host-process-integration-final.xml) and [70 host-file/action/permission API cases](../reports/live-system-access-20261213-1100/host-files-action-http-tests.xml), all passing in their saved runs. These are overlapping runs at successive revisions; they must not be added as a unique-test total. Additional browser evidence consists of 17 passing owner-browser cases, the 14 passing legacy subset described above, and 45 passing policy/cache cases. These runs also overlap prior host/core coverage.

The broader sweep collected 1,239 nodes but exited 124 without a final pytest summary: its progress record contains 1,175 passes, 24 skips and eight failures, leaving 32 collected nodes without a completed outcome. The two functional failures later passed their focused suites. Six SVG golden comparisons still failed; provenance supports a pre-existing shared-shell/dashboard baseline mismatch but does not prove every page difference pre-existing. No baselines were regenerated. Of the unfinished nodes, 28 non-golden UI cases later passed and four goldens—memory, STT, history and search—remain unrun. This is not an all-green broad sweep, and the saved log does not establish the cause of its timeout.

Sources: [collected nodes](../reports/live-system-access-20261213-1100/regression-collected.txt), [progress/node mapping](../reports/live-system-access-20261213-1100/regression-failed-nodes.json), [visual triage](../reports/live-system-access-20261213-1100/ui-regression-triage.md), [six reproduced mismatches](../reports/live-system-access-20261213-1100/ui-snapshot-triage.xml), [28 completed non-golden UI cases](../reports/live-system-access-20261213-1100/ui-unfinished-tests.xml).

## Tested UI paths and release boundary

Component/fixture validation covered:

- **TUI:** F5 Settings → ACCESS → Approval mode → Ask / Full system access; Review pending → Approve / Deny. F9 Activity → R / Review reaches the same approval review.
- **HUD Mission Control:** Approval settings → Ask / Full system access; Review pending → exact command and cwd → Reject / Approve and run.
- **Checks:** approval backend tests; TUI approval settings/review at 100×36 and 80×24; existing F5/desktop tests; a HUD production build; `verify_approval_settings.cjs` and `verify_mission.cjs` in fresh Chrome profiles with a mock API; `verify_proxy_host.cjs` against an isolated upstream. These are not production acceptance claims.

Release artifacts and test reports are collected in [reports/live-system-access-20261213-1100](../reports/live-system-access-20261213-1100/). Final runtime and mapped-window evidence accompanies the delivered files; the focused UI checks above remain component/fixture evidence and are not a claim that every UI interaction was repeated against production. The canonical HUD source is `packages/hud`; a separately served old `holo-deck` directory must not be mistaken for the rebuilt HUD.

## Upstream design references

These are design references, not copied implementations. Links were checked on 2026-12-13; their branch contents may evolve.

- **Pi:** [bash tool](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/bash.ts) and [exact-edit tool](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/edit.ts): general command execution, working-directory/output contracts and exact text edits. The former `badlogic/pi-mono` URLs redirect to this repository.
- **OpenCode:** [shell implementation](https://github.com/anomalyco/opencode/blob/dev/packages/core/src/shell.ts) and [permission implementation](https://github.com/anomalyco/opencode/blob/dev/packages/core/src/permission.ts): process execution and explicit permission decisions.
- **Codex:** [shell specification](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/shell_spec.rs) and [approval handling](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/approvals.rs): general shell/session interfaces and authorization kept distinct from tool results.
