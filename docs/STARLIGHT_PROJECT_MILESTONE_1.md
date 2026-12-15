# System agent milestone 1 — scoped project repair

Implementation of the first Phase 1/2 slice of STARLIGHT_SYSTEM_AGENT_PLAN.md.
The plan was read in full. The normal voice/TUI and existing permission
configuration are unchanged. This feature is experimental, default off,
and is currently selected explicitly via a local CLI session.

## Changed files

- engines/voice/brain/capabilities.py: trusted registry records, discovery,
  adapter loading, argument validation, authorization and receipt checks.
- engines/voice/brain/workspace_capabilities.py: migrate the five existing
  isolated workspace handlers without expanding their authority.
- engines/voice/brain/universal.py: registry dispatch for those handlers;
  explicit, local-owner project session entry point. Existing normal tools
  retain their names, validations, approval policies and execution flow.
- engines/voice/brain/project_session.py: bounded private Git baseline,
  project grants, observations, staged edits, read-only test execution,
  test identity checks, diff, conflict-aware single-file apply/undo.
- engines/voice/brain/project_agent.py: model-driven bounded
  observe/execute/verify loop, shared activity and durable task receipts.
- scripts/project_agent.py: explicit local Unix-user CLI control surface.
- engines/voice/tests/test_project_agent.py: 17 additional tests.
- This document.

## Try the experimental CLI

From the repository directory, on an intentionally selected small Python
Git project with an existing unittest tests/ directory:

    /opt/starlight-venvs/moonlight-v2/bin/python3 scripts/project_agent.py --project /path/to/project --permission inspect --permission edit --permission run

This stages changes only in a private copy. Read the diff and inspect the
session manifest before authorizing host application. To authorize one
source-file application for a new repair session, use the same command
with --apply. Ctrl-C cancels the current CLI session. To undo an applied
checkpoint, explicitly run:

    /opt/starlight-venvs/moonlight-v2/bin/python3 scripts/project_agent.py --undo CHECKPOINT_ID

The CLI opt-in applies only to that process. No service flags are changed.
Session IDs are random. Private snapshots and manifests live under
XDG_STATE_HOME/starlight/project-sessions (default ~/.local/state).
They include selected source contents for verification and inverse
checkpoints; do not share them. Retention/cleanup and cross-turn reopening
of a staged repair are not implemented yet. The user may remove a closed
session directory manually after deciding its undo evidence is no longer
needed. Do not remove an uncertain checkpoint before investigating it.

## Runtime scope and safeguards

Grant issued by the local CLI, not by a model or file contents. No voice
identity alone grants access. Grant checks the operation, selected root
identity, resolved relative target, cancellation, expiry and use limit.
Only the six project tools are visible in this session; normal host tools
are not exposed. The model cannot issue --apply or undo. Project model
inference is restricted to verified loopback llama.cpp.

Snapshot the actual working tree versions of eligible tracked and
nonignored untracked files, not a clean checkout. Preserve the Git index
and inventory, fail on unsafe links or conflicting versions. Known secret
names, hidden paths, binary data and unsupported extensions are excluded.
The name/extension filter cannot detect secrets embedded inside otherwise
eligible source. Selection authorizes local reading of these files. Initial
limits: 1000 inventory paths, 24 MiB included source bytes, 256 KiB/file.
Only an existing non-test Python source can be precisely edited; multi-file
staging is supported, but host application supports one file per session.
No create/delete/rename, network, privileged access or arbitrary build
commands are exposed in this capability family.

The test runner imports stdlib unittest before exposing project imports,
runs the original tests in a read-only private Bubblewrap mount with no
network, separates bounded stdout/stderr, and captures actual exit code,
duration, cancellation, test IDs/counts and success/failure. The runtime
requires a reproduced failure followed by passing the same identities and
counts, unchanged included test files, and current snapshot digest.
Tests are not a malicious-code-proof oracle: source can intentionally
subvert a testing framework or print false diagnostics. Additional
independent oracles and stronger sandbox aggregate resource limits are
needed before running adversarial projects. Existing tests can fail due to
excluded dependencies or unavailable packages; these are blocked cases.

Application requires a separately granted apply effect, matching original
file versions and Git index, verified private diff, and a durable inverse
checkpoint. The Linux atomic exchange checks the actual displaced inode;
if a concurrent write is detected at exchange, restore the displaced
version when safe, otherwise retain both versions and mark uncertain.
Undo checks the exact applied version before replacing it with baseline.
No Git reset, staging, commit or broad cleanup. Pending/uncertain apply or
undo is never automatically replayed. This is not a transaction over
arbitrary concurrent programs: an editor holding an old open inode or
uncooperative same-user directory moves remain risks. Close active edits
before applying; use stage-only mode when uncertain. Multi-file atomic
application/recovery, actual crash-injection reconciliation, ACL/xattr
preservation and F5 grant management remain pending.

The local CLI uses the existing inference broker within its own process;
it is not yet a cross-process foreground-voice scheduler. It is therefore
not enabled as an unattended/background coding worker. F9 integration
and microphone-to-audio latency must be validated before enabling it.

## Actual live evaluation

LFM3-1.7B, verified local 12288 context, native SSE tool calls.
Temporary Git fixtures included staged and unstaged comments on the
repair target, unrelated unstaged documentation, nonignored untracked
notes and excluded .env fixture content. No actual user project was edited.

Initial live run: 1/2 passed; a multiple-tool response was rejected in the
first case. Refined loop allows up to three independent observation calls
including at most one fixed test command, but edits must be single-step.
One rejected batch may receive a model-driven correction. No mixed
mutation batch executes.

Final development canary: 2/2 passed, not a general accuracy estimate.
- Arithmetic: model located src/math_ops.py, reproduced one failure
  in two tests, replaced only subtraction with addition, reran identical
  tests (2 pass), showed exact diff. 7 calls, 5.094 s. The harness explicitly
  applied and undid the patch, verifying original bytes, Git index and
  dirty status, unrelated files, and test oracle.
- Billing: model located billing/rates.py, reproduced two failures,
  replaced only addition with multiplication, passed both unchanged
  tests and showed exact diff. 7 calls, 4.316 s. The harness changed the
  target after verification; apply refused and preserved the concurrent
  edit and unrelated changes.

Focused regression: 121 passed, including real sandbox tests, expiry,
revocation, cancellation, denied operations, path escapes, symlink and
hardlink rejection, skipped tests, invalidated proof, concurrent exchange,
undo conflicts and model-selected observation batching. Fake provider
tests are distinguished from live LFM3 cases.

Full backend regression: **795 passed, 24 skipped, 0 failed** in 53.84 s; exit 0. All five production services active. The project-agent flag is absent from the production voice process. No services restarted.

Full test command (from repo root):

    PYTHONPATH="$PWD/engines/voice:$PWD" /opt/starlight-venvs/moonlight-v2/bin/python3 -m pytest -q engines/voice/tests engines/tts/tests

Exact traces, backups and regression artifacts:
reports/jarvis-runtime-upgrade/system-agent-m1-20261213-021755/

UI fingerprints 242/242 unchanged. Of 325 pre-existing dirty source
fingerprints, 324 were unchanged; only intended universal.py integration
differed. Existing logs/vram.csv has unrelated whitespace warnings; no
cleanup, checkout or reset was performed.

## Release decision and next milestone

First narrow repair exit demonstration achieved, not full Phase 1 or 2.
The full 1000-command suite and new 48x3 held-out suite have not been run
in this milestone. No 90% held-out accuracy, crash-recovery or latency gate
is claimed. The project capability is not deployed in the production voice
service. All new capabilities remain explicit local CLI opt-in.

Next implement an independently authenticated durable project session
manager with explicit re-open/revoke and checkpoint recovery, followed by
multi-file apply/undo with per-file evidence and conflict tests; broaden
test/build command adapters and extend frozen held-out evaluation before
expanding into host/desktop or autonomous background workers.

Rollback: leave project flag off and do not start the CLI. If code-level
rollback is required, compare the saved universal.py backup against the
current file and reverse only the registry/project entry-point additions;
preserve intervening changes. New project modules can remain unused.
Preserve project session manifests and inverse snapshots. Never reset the
repository or replay an uncertain operation.

