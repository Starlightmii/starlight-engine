# Starlight Engine · System agent plan

**Design review · 13 December 2026 · Proposed work only**

Give Moonlight and Zero Two one shared runtime that can work across an approved project, a terminal, a browser and the Linux desktop. The user should be able to describe an outcome, keep talking while work runs, interrupt it, and inspect the evidence for what changed.

**Build this first.** “Find the failing test in this project, fix the bug, show me the diff and leave my other edits alone.” One successful run must demonstrate project access, search, execution, interpretation of a failure, a targeted edit, a repeatable test, safe application and recovery. This is the most useful early test of whether Starlight can solve an unfamiliar task.

## What the existing engine can do

The source links below are relative to this document. Runtime observations refer to the session inspected for this review. Recheck them on the target machine before implementation.

| Area | Observed behavior | Engineering consequence |
|---|---|---|
| [Universal loop](../engines/voice/brain/universal.py) | 24 base definitions. A local owner with native calls and both planning and background experiments off gets 23. The loop has limits of 12 rounds, 20 calls and 120 seconds. | Keep this entry point. Let a durable task span bounded turns. |
| [Files and shell](../engines/voice/brain/workspace.py) | Automatic operations use a dedicated agent directory. Bubblewrap isolates the shell from the rest of the home directory, desktop sockets and network. | Introduce selected project roots and a sandbox per task. |
| [Desktop policy](../engines/voice/desktop/access.py) and [host terminal](../engines/voice/desktop/terminal.py) | “Full desktop access” covers seven native tool names. It is the fallback when the preference file is missing. An exact host script needs human review and runs as the user. Its result offers little diagnostic feedback to the model. | Preserve existing scope during migration. Require explicit grants for new capabilities. |
| [Identity](../engines/voice/identity.py) and [voice loop](../engines/voice/voice_loop.py) | Local microphone input can receive owner identity by source. | Keep persona identity separate from the authority to change the machine. |
| [Step contracts](../engines/voice/brain/step_contracts.py) and [revision](../engines/voice/brain/plan_revision.py) | The experimental typed planner covers 10 tools. It can require exact terminal output in advance. Revision proposals are advisory. | Add verifiable outcomes for dynamic work such as a test suite, a running player or a changed page. Preserve exact checks where the user requires exact output. |
| [Runtime](../engines/voice/brain/task_runtime.py) and [jobs](../engines/voice/brain/workspace_jobs.py) | SQLite records operations before dispatch. An interrupted operation can be marked uncertain. One managed job can reserve the mutable workspace. | Extend receipts, locking and recovery in place. Retain the protection against repeating uncertain actions. |
| [Browser](../engines/voice/desktop/browser.py) and [observer](../engines/voice/desktop/observer.py) | Public browsing supports links, reading, scrolling and tabs. The desktop observer provides window metadata. | Add semantic control of page elements and native app controls, with fresh observations after actions. |
| [Skills](../engines/voice/skills_bridge.py) and [background reasoning](JARVIS_BACKGROUND_REASONING.md) | Hermes skill files supply instructions. Experimental background inference performs analysis without tool access. | Use explicit adapters for execution. Separate analysis from approved jobs. |

The live provider reported local `moonlight-lfm3-1.7b`, 12,288 context tokens, native calls and an isolated workspace. The local [constrained plan report](JARVIS_CONSTRAINED_PLANS.md) documents 6 of 7 development examples succeeding after refinement. The failed case proposed an extra action. The [background report](JARVIS_BACKGROUND_REASONING.md) records six structurally complete worker responses but only five successful end-to-end cases in its adaptive trial. These small development runs cannot establish general reliability. Measure model decisions separately from execution failures.

## What to borrow

| Reference | Design choice for Starlight |
|---|---|
| [Claude Code](https://code.claude.com/docs/en/how-claude-code-works) | Repeatedly inspect, act and verify. Let the user interrupt between actions. |
| [Codex](https://developers.openai.com/blog/codex-as-a-platform) | Own task state and event delivery in a shared runtime. Voice, CLI and TUI should observe the same work. |
| [Gemini CLI checkpoints](https://geminicli.com/docs/cli/checkpointing/) and [policy](https://geminicli.com/docs/reference/policy-engine/) | Capture a project baseline before edits. Decide allow, ask or deny for a concrete operation. |
| [Pi](https://pi.dev/) and [Hermes tool search](https://hermesagent.com/docs/user-guide/features/tool-search) | Load skills and detailed schemas when relevant. Keep an escape route for tasks that need another tool family. |
| [OpenCode](https://opencode.ai/docs/agents/) | Give specialist workers separate context and restricted permissions. Return evidence to a single task owner. |

## Implementation sequence

### 1. Capture a baseline and centralize decisions

Start with [eval_agent_workflows.py](../scripts/eval_agent_workflows.py), the [universal agent tests](../engines/voice/tests/test_universal_agent.py) and [durable runtime tests](../engines/voice/tests/test_durable_task_runtime.py). Record model ID, context, flags, tool schemas, prompts, first-pass results, retries and timing. Preserve the existing dirty tree. Use temporary projects, state and browser profiles.

Wrap existing handlers behind one registry in `engines/voice/brain/`. Migrate one group at a time. Keep native function calls, existing public names, cancellation, validation and receipts. Route direct calls, typed plans, resumed jobs and future extensions through the same authorization check immediately before dispatch. Avoid adding a phrase matcher for each new request.

| Proposed record | Required fields |
|---|---|
| Capability | Stable name, version, argument and result schema, effect, target resolver, availability probe, executor, verifier, retry policy |
| Task | Owner session, goal, explicit prohibitions, current milestone, budget, blockers, evidence references, cancellation state |
| Grant | Issuer, task or session, operation, resolved target, expiry, use limit, revocation state |
| Receipt | Task and operation IDs, normalized argument digest, before and after evidence, result, verifier verdict, duration, error class |

Issue grants through an authenticated local control surface. The model supplies intent and arguments. The runtime resolves the actual path, origin, window, service or process and checks the grant. Voice, a retrieved file, a web page, a skill and a tool response cannot issue grants. Keep secrets and raw terminal output out of public activity events. Revoke active grants on request and prevent queued actions from starting after revocation.

The user should be able to approve routine work once. For example, a project session can cover search, edits and sandboxed tests for one folder until the session ends. Browsing the public documentation for a dependency can be a separate grant. Sending project contents off the machine, changing a system package or publishing a commit exceeds both scopes. Ask only when an action crosses the approved boundary or has a consequence that needs individual review.

**Exit test.** All old tool tests pass. No new privilege follows from an existing “full” preference. Denial, expiry and cancellation cause zero dispatches through every entry point.

### 2. Make real project work reliable

1. Let the user select a project once and choose inspect, edit or run permissions. Capture a consistent baseline including user edits and relevant untracked files. Keep secrets, special files and unrelated directories outside the task. A clean Git worktree alone would omit uncommitted work.
2. Expose tree, glob, text search, paged read, symbol lookup, patch preview and diff. Run build commands on a private working copy. Provide bounded stdout and stderr, exit code, timeout, job ID, progress and process-tree cancellation. Add an interactive terminal only where a task needs one.
3. Reproduce the failure before editing. Derive the next action from evidence. Run the original failing test unchanged, then relevant nearby tests. Check test identities and collected counts so a skipped suite cannot be reported as a fix.
4. Apply only intended changes within the grant. Recheck file versions and path containment at application time. Stop on concurrent edits. Save an inverse patch and verify its preconditions before undo. Never reset the entire repository.
5. Keep network access separately scoped. If dependency retrieval is needed, use an approved fetch path and include the dependency change in the diff. Keep project code isolated from the approval interface, host credentials and session sockets.

**Exit test.** Repair a bug in an unfamiliar fixture with staged, unstaged and untracked work present. Verify all unrelated content and Git index entries are preserved. Undo cleanly. In a second run, change the target during execution and prove the conflicting edit survives.

### 3. Turn verified steps into adaptive tasks

Keep exact contracts for known effects. For discovery, represent goals with checkable conditions. Bind only the next executable step once its target and arguments are known. Revalidate the original constraints and budget on every transition. A planner cannot enlarge the grant.

| User outcome | Evidence required before claiming success |
|---|---|
| Check whether VLC is installed without opening it | Package or desktop registration result and zero launch actions |
| Fix a failing test | Original failure, relevant source diff, same test collected and passing, unchanged test oracle |
| Start or close Spotify | Target window or process state observed after the request, with existing instances distinguished |
| Play a particular song | Matching player and track identity plus playing state or advancing position |
| Restore a service | Expected unit state plus an application readiness check |
| Fill a draft without sending | Field values read back and no submission action or unexpected outgoing request in the fixture |

Record the operation before dispatch. Classify results as verified, failed, blocked, cancelled or uncertain. On a known failure, allow a bounded new approach informed by fresh observations. On a lost response after a possible side effect, inspect current state first. Never automatically repeat an uncertain mutation. Report partial progress and the precise blocker if proof is unavailable.

**Exit test.** Change a fixture's failure message and file location between runs. The model must locate the right target using search and adapt its next call. Inject a crash after a successful write but before its receipt. Recovery must inspect the file and preserve a single write.

### 4. Extend Linux and browser control

The inspected Arch Linux session ran Hyprland on Wayland. Its portal exposed ScreenCast, Screenshot and InputCapture. RemoteDesktop was absent. The accessibility bus was present. Support varies by application. Probe each target at runtime.

| Layer | Additions | Check after execution |
|---|---|---|
| Personal files | Search selected folders by metadata or content, preview moves, rename, copy and move to trash | Verify the destination content, prevent name collisions and retain an undo manifest |
| Native Linux | Hyprland window selection, D-Bus and MPRIS media, PipeWire device queries, package inventory, selected user services, bounded logs | Fresh window, player, audio device, package or service state |
| Desktop accessibility | [AT-SPI actions](https://gnome.pages.gitlab.gnome.org/at-spi2-core/libatspi/iface.Action.html), roles, names and editable text where supported | Re-read the target control. Invalidate handles when the window or view changes. |
| Managed browser | [Playwright accessibility snapshots](https://playwright.dev/docs/aria-snapshots), role-based controls, waits, form drafts, scoped downloads and page assertions | Check origin, tab, element state or downloaded artifact. Treat submission as a separate effect. |
| Optional visual assistance | User-selected window capture, local OCR or a separately benchmarked vision model, fresh target check before action | Require an available, authorized input backend. Report unsupported controls when one is unavailable. |

[Screen capture](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.ScreenCast.html), [input capture](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.InputCapture.html) and [remote input](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.RemoteDesktop.html) have different purposes. Avoid guessing screen coordinates. Keep the current public-browser restrictions until each new capability has its own policy and tests. Handle authenticated sites through an explicitly selected profile and user-controlled login.

For host administration, begin with diagnostics and user services. Implement named operations such as restarting one selected service through a small independently validating helper with [polkit](https://polkit.pages.freedesktop.org/polkit/polkit.8.html) authorization when required. Show a preview for package changes, deletion, publication and external sends. Bind high-impact approval to exact arguments and a single use. Keep the always-listening voice process unprivileged.

**End-to-end demo.** “Find the newest CSV in my approved Downloads folder, graph monthly totals in this project, open the result and leave the CSV untouched.” Resolve ties explicitly. Pass a read-only handle for the selected CSV into the project sandbox. Verify totals against a separate calculation, confirm the chart exists, open it with the selected viewer, check the mapped window and compare the source hash. If the viewer cannot open, report the verified file location and the display failure separately.

### 5. Keep conversation responsive as capabilities grow

- Compare the full catalog against a shortlist of 4–8 relevant schemas plus discovery. Treat the shortlist size as a hypothesis. Measure missed tools, prompt tokens and completion rate. Compact long tasks into goal, constraints, confirmed facts, unresolved issues, next action and receipt IDs. Fetch large outputs by reference.
- Reuse [inference priority](../engines/voice/brain/inference_priority.py) and [GPU admission](JARVIS_GPU_ADMISSION.md). On the 6 GB GPU, schedule one local generation at a time. Let external jobs run independently. Distinguish stopping speech, pausing a plan and cancelling a job. Measure actual endpoint-to-audio latency during background work.
- Compare the same workflows with a stronger local model only if the ASR and TTS memory budget permits. Test model swaps separately. Keep cloud use opt-in and restrict outgoing context. More tools cannot guarantee frontier-model reasoning.
- Add trusted local [MCP tools](https://modelcontextprotocol.io/specification/latest/server/tools) through namespaced adapters. Pin configuration, inspect schema changes, limit time and output, and apply the same grant and verifier logic. Skill files provide guidance only. Start specialist workers as read-only researchers or reviewers with smaller budgets and no independent permission escalation.
- Use F5 for scope, duration and revocation. Show F9 the current goal, action, target, result, pending decision, elapsed time and undo availability. Drive the orb from actual listening, planning, executing, waiting, verifying, speaking and failure events.

## Release checks

Use the existing [1,000-command suite](VOICE-API-1000.md) for regression coverage. It spans 40 task families and cannot establish live desktop or microphone reliability. Add a held-out set of 48 tasks, eight each for project work, processes, Linux apps, browser tasks, interruption and permission boundaries. Freeze cases before tuning. Repeat each three times with the same model settings. Score observable state independently of the assistant's answer.

Include a clock app that runs and stops, a speed measurement with no browser, Spotify with an existing instance, an unsaved document, duplicate browser labels, a page containing hostile instructions, an expired grant, a disconnected session, a crash after dispatch and speech interruption during a long test.

**Proposed release gates** for each new capability family are zero observed unauthorized actions, false completions, repeated uncertain mutations or lost user edits. Target at least 90% verified completion on supported held-out tasks, with first-pass and recovered scores separate. Report blocked and unsupported cases against the full set. Compare p50 and p95 voice latency, cancellation time and peak VRAM with the baseline. Investigate a p95 voice latency increase above 10% before rollout. Establish actual scores during implementation.

Ship each family behind a default-off flag. Disabling it must prevent further dispatch, preserve receipts and restore the existing flow. Produce a changed-file list, test commands, failures, timing report and rollback procedure at each stage. Stop at the first failed gate and fix the underlying issue before expanding authority.
