# System agent milestone 2 — durable scoped project execution

Continuation of STARLIGHT_SYSTEM_AGENT_PLAN.md and
STARLIGHT_PROJECT_MILESTONE_1.md. Development remains local-first and
explicitly scoped. No production service, UI or model configuration was
changed.

## Implemented

- Common capability registry for all established universal-agent tool
  definitions, including existing desktop approval interception and
  structured result validation. Existing target-specific policy and
  executor behavior remain in their respective adapters. This is not yet
  a unified persistent grant policy for all legacy effects.
- Persistent selected-project checkpoints, fresh local grant on reopen,
  durable revocation marker, generation fence, per-operation session
  lock, and per-project application lock. A stale in-memory session
  cannot dispatch after a newer local grant replaces it.
- Durable project goals and test receipts. Explicit CLI application of
  an already verified checkpoint requires no further model inference.
- Journaled application and undo for 1–16 existing Python source files.
  Preflight all targets and the Git index; retain per-file versions and
  inverse snapshots. Recovery observes actual versions and never
  automatically replays pending writes.
- Common Bubblewrap runner for unittest, optional Python compilation,
  and explicitly granted sandbox shell commands. Split stdout/stderr,
  timeouts, process-tree cancellation, bounded output, 64 MiB temporary
  filesystem, disabled nested user namespaces, no network and read-only
  project snapshot. Command permission is separate from test permission.
- Adaptive model-driven repair loop: observation-dependent tool
  availability, bounded calls, unchanged-inspection reuse, one staged
  edit per batch, independent test verification, compact recovery,
  version-checked line patches and syntax checks. Stop when the actual
  repair proof is complete rather than asking the model to repeat it.
- Local read-only list, status and full diff preview, without reopening
  an execution grant.

## Changed files

- engines/voice/brain/capabilities.py
- engines/voice/brain/core_capabilities.py (new)
- engines/voice/brain/universal.py
- engines/voice/brain/project_session.py
- engines/voice/brain/project_transactions.py (new)
- engines/voice/brain/project_agent.py
- engines/voice/brain/sandbox_runner.py (new)
- engines/voice/tests/test_project_agent.py
- scripts/project_agent.py
- scripts/eval_project_agent.py (new)
- This document.

## Local CLI

Use the existing moonlight virtual environment from the repository root:

    /opt/starlight-venvs/moonlight-v2/bin/python3 scripts/project_agent.py --project /path/to/project --permission inspect --permission edit --permission run

Stage-only is the default. Optional --permission command grants bounded
sandbox build/diagnostic shell commands; it does not grant host execution.
Use --apply only when intentionally authorizing the verified source-file
application. Existing local session controls:

    scripts/project_agent.py --list
    scripts/project_agent.py --status SESSION_ID
    scripts/project_agent.py --preview SESSION_ID
    scripts/project_agent.py --resume SESSION_ID --permission inspect --permission edit --permission run
    scripts/project_agent.py --apply-existing SESSION_ID --apply --permission inspect --permission edit --permission run
    scripts/project_agent.py --revoke SESSION_ID
    scripts/project_agent.py --recover SESSION_ID
    scripts/project_agent.py --undo SESSION_ID

Prefix each command with the same Python interpreter above. Revocation
is irreversible for that session ID; start a new session for a new
grant. Recovery only reconciles observations and manifests. It never
reruns a write. Explicit undo is a new local owner operation. Retained
temporary files after a crash may require manual review.

## Evidence and benchmarks

Report directory:
reports/jarvis-runtime-upgrade/system-agent-m2-20261213-022430/

Focused project tests: 26 passed after persistent session and recovery
changes, 30 after the build/command adapters, 31 after the adaptive loop,
33 after version-checked line recovery. Tests include real subprocess
termination after atomic exchange, halfway through a two-file batch,
and during undo; same-inode recovery confirms no repeated write.
Cross-process revocation cancelled a running real test. GCC built and
ran a real tiny C executable inside /tmp in the isolated sandbox.
Tests exercised separate output, read-only project mount, timeouts,
cancellation, stale versions, syntax errors and denied test edits.

Frozen development fixture set (eight small Python Git projects,
original tests plus independently run hidden behavior checks):
- Initial loop: 5/8, median 6.290 s, p95 7.309 s.
- Adaptive loop: 8/8, 6 first-pass, median 3.287 s, p95 6.472 s.
- Three repeated runs of the adaptive loop: 21/24, 18 first-pass,
  median 3.138 s, p95 25.412 s. Three failures: one ordering and two
  two-file repairs. This is 87.5%, below the plan's 90% target.
- Version-checked line recovery targeted follow-up: 4/6, 1 first-pass,
  median 12.752 s, p95 21.410 s. Not sufficient to claim improved
  overall reliability or a full release gate.

These were development fixtures used during tuning, not an independent
held-out release benchmark. The evaluator checks exact permitted changed
paths, original tests, hidden behavior, staged/unstaged comments,
unrelated files, original Git index, successful undo or conflict
preservation. Initial failed repairs were not applied to host fixtures.
No actual user project was repaired during evaluation.

Common registry focused regression: 198 passed. Final full backend
regression: **813 passed, 24 skipped, 0 failed**, exit 0 in 71.29 s.
Exact results are in backend-regression.log/.xml/.exit.
All 242 mapped UI source hashes unchanged; 326/332 pre-existing dirty
source hashes unchanged, with only the six intended source files
modified. All five production services active, voice health OK,
mic unmuted, local mode, LFM3 context 12288, project flag absent in
production. No service restart.

## Limits and release decision

Multi-file application is a journaled sequence of atomic individual
file exchanges, not a globally atomic filesystem transaction. A
concurrent editor can still cause a partial or uncertain outcome.
Recovery preserves evidence and requires explicit undo/review;
it does not replay. Same-UID local process access is not an adversarial
security boundary. Old open file descriptors, external directory moves,
and metadata not supported by the current file adapter remain limits.
Known secret names and unsupported files are excluded; this is not a
content-level secret scanner. The private snapshots contain selected
source and must remain private. Retention, cleanup and adversarial
test-oracle hardening remain pending. Sandbox limits are per-process
and bounded wall/output/tmp storage, not a complete aggregate cgroup
resource governor.

The current project repair oracle is Python unittest, not arbitrary
project build systems. Optional shell commands and compilation do not
replace the original repair oracle. Multi-file source creation/deletion
and Git index mutation remain unsupported. Project sessions are explicit
local CLI opt-in, not exposed through ordinary voice requests. The
existing in-process inference broker is not a cross-process production
voice-priority guarantee. F5/F9 and physical audio latency gates are
not implemented/validated for the new project capability.

The repeatability gate failed. Per the master plan, do not broaden
host authority or enable autonomous background coding in production.
The existing 1000-command suite and 48x3 independent held-out release
suite have not been run in this milestone. Prioritize better general
repair reasoning and evidence-grounded edit selection; benchmark a
compatible stronger local model only within actual ASR/TTS VRAM
headroom. Continue managed terminal/desktop/browser permission
migration only after the relevant release gates are met.

Rollback: leave project flag disabled and do not invoke the experimental
CLI. For code rollback, compare the saved pre-milestone source backups
against current files and reverse only the changes from this milestone;
do not reset or overwrite intervening user edits. Preserve all durable
checkpoint and inverse data, especially uncertain transactions.

