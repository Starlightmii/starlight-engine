# System agent milestone 4 — proposal recovery and memory admission

Continuation of STARLIGHT_SYSTEM_AGENT_PLAN.md. The earlier focused repair
implementation (milestone 3) is preserved. Production services and flags
are unchanged.

## Evidence before changes

The earlier focused strategy completed 22/24 development trials, median
1.123 s. Its original frozen holdout was interrupted after seven cases:
three verified successes. The subsequent advisory target-ranking strategy
completed only 2/8 on that same set, median 10.187 s. The holdout file hash
matches the original freeze. These reused cases are now diagnostic examples,
not an independent held-out release benchmark. The range-intersection
repair passed its visible tests but failed an independent behavior check.
Passing a visible test suite is not proof of general correctness.

A six-request live proposal probe compared native tools with structured
JSON on three development cases. Structured output was well-formed in all
three, but one proposed the unchanged implementation. This was a protocol
probe, not a repair-accuracy benchmark.

## Implementation

- engines/voice/brain/provider.py: optional structured response schema in
  the existing strict cancellable SSE transport. Reject simultaneous tool
  schemas, speech candidates or unsupported server types.
- engines/voice/brain/focused_repair.py: optional alternating proposal
  recovery after a rejected native candidate, strict complete JSON parsing,
  duplicate-key rejection, exact observed target IDs and bounded body.
  The model proposes a function body; the existing registry and sandbox
  trial enforce permissions, source versions and original test evidence.
  No automatic fallback on transport failures. Original native-first
  behavior remains available. New strategy requires both the existing
  focused-repair flag and STARLIGHT_EXPERIMENTAL_REPAIR_PROPOSALS=1.
- engines/voice/brain/repair_admission.py (new): conservative host memory
  admission for optional work. Require at least 1536 MiB MemAvailable
  and full memory PSI avg10 below 5%. Unknown or malformed samples defer.
  These are engineering policy thresholds, not calibrated performance
  guarantees or a cross-process scheduling mechanism.
- scripts/eval_project_agent.py: preflight memory, production activity
  and token-count API; terminate incomplete evaluations on identified
  infrastructure failures rather than presenting them as completed
  accuracy benchmarks. Frozen holdout fixtures unchanged.
- engines/voice/tests/test_focused_repair.py,
  engines/voice/tests/test_provider_stream.py,
  engines/voice/tests/test_repair_admission.py (new): protocol, dispatch,
  rejection and resource pressure tests.

## Verification

Reports: reports/jarvis-runtime-upgrade/system-agent-m4-20261213-093735/

75 focused tests passed in 9.65 s before memory admission changes.
Eight targeted admission and recovery tests passed in 0.75 s after
those changes (one overlaps the previous focused suite).

The live proposal evaluation returned zero of eight because every case
timed out in local API calls before inference. This is not a usable
comparison of model repair quality. Server diagnostics later showed
healthy endpoints and a successful small exact token-count request.
Host resources were constrained: 677 MiB available RAM, 10713 MiB swap
used, 955 MiB free GPU memory. A later sample measured 944108 KiB
MemAvailable and 9.28% full memory PSI avg10. No application was killed,
no cache dropped and no model swapped. The new admission check correctly
deferred the next benchmark with 1007 MiB available and 11252 MiB swap
used. No repair was dispatched in the deferred run.

Full regression deliberately not rerun under memory pressure; the last
full regression recorded in milestone 2 was 813 passed, 24 skipped.
Production verification: 5/5 services active, health OK, mic unmuted,
local mode, LFM3 context 12288, idle slot. Project, focused repair, new
proposal and background reasoning flags absent in live voice process.
242/242 mapped UI files unchanged. 335/340 prior dirty source fingerprints
unchanged; only five intended existing files changed. Targeted git diff
check passed. No services restarted.

## Release decision

The coding accuracy gate remains unmet. Do not broaden system authority,
deploy the new proposal strategy, or claim improved accuracy. The
experimental memory gate is checked between operations, not a guarantee
against pressure that develops during a native call or a sandbox test.
A full regression and fresh independent held-out evaluation are required
when resource admission permits. Preserve the exact model and voice
configuration until a separate, resource-admitted model comparison.

Rollback: keep STARLIGHT_EXPERIMENTAL_REPAIR_PROPOSALS disabled; compare
pre-change backups in this report directory and reverse only the
milestone edits if required. Do not reset the dirty repository.
