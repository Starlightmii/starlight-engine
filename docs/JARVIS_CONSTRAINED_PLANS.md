# Constrained typed-plan authoring (experimental)

Requires all previous plan/review flags plus
STARLIGHT_EXPERIMENTAL_CONSTRAINED_PLANS=1. Production stays off.

The model explicitly selects create_typed_plan({}) before planned effects.
A fresh, no-tools structured generation authors actions and a step budget
from the latest user request. A per-tool discriminated grammar is generated
from the real native capability catalog, including required exact terminal
output. The grammar cannot authorize new tools or substitute for runtime
validation. A fresh independent projection uses the same exact grammar.
The semantic and permission checks remain separate; all must agree on
the exact effects, and the effective positive budget remains the minimum.
The discriminated review grammar also excludes contradictory verdict/count/issue combinations. A retry cannot increase a previous valid draft or positive review budget, and cannot convert a prior save-only draft into execution. No reviewed action list automatically replaces the draft. A rejected or
structurally invalid draft/review permits one fresh model-selected authoring
attempt with only a bounded issue code. Transport errors, cancellation
and explicit no-execution vetoes stop. Direct-tool fallback after authoring
remains blocked. No semantic phrase routing is introduced.

Save-only: the draft must select zero, the permission classifier explicitly
return none, and the exact full projection match with zero. Semantic
review must match the actions. A zero-budget one-use ticket can create a
durable paused plan with no lease and zero executed steps. Raw mutation
payloads are discarded; resume still requires the current user request
and exact arguments, one step per turn. An ambiguous permission result
does not create a plan. A positive author budget with a zero permission
verdict stops rather than silently converting into a save-only action.

The same local model performs all passes, so shared semantic errors remain
possible. Grammar validity is not correctness. The strict exact match
can reject equivalent implementations. Requests bypassing authoring are
not covered by this experimental feature. Existing approvals, isolated
workspace, operation receipts, cancellation and no-replay boundaries
remain unchanged. No UI or model configuration changes.


## Live evaluation (2026-12-13)

LFM3-1.7B, 12,288-token context, existing local llama.cpp server. All real
test effects were fenced to temporary workspace/state directories. No
production history, user files, desktop or physical audio was modified.

The initial broad argument schema allowed fields from unrelated tools.
The per-tool discriminated schema generated structurally valid native
arguments in six direct probe cases, although the root-directory request
was misinterpreted in one. Initial end-to-end constrained authoring: 1/7
passed. Direct synthetic draft comparison showed unwanted plan files,
terminal substituted for arithmetic/listing, file rewrite substituted
for edit, and inconsistent zero-budget verdict. These are substantive
interpretation errors, not formatting differences.

Refined native capability guidance and discriminated review verdicts:
6/7 live end-to-end acceptance cases passed:
- guided write/read/calculation: 3/3 checkpoints, 5.780 s;
- natural-language write/read/calculation: 3/3, 6.155 s;
- pause after first action: 1/2, 3.562 s;
- pause after second action: 2/3, 4.619 s;
- save-only: durable paused 0/2, no executable lease, 3.069 s;
- write/edit/read: 3/3, verified final contents GREEN, 5.556 s;
- explicit shell plus directory listing: FAILED, extra proposed action,
  no execution, 13.392 s. The model did not select a successful revision.

These are development canaries, not held-out estimates of general model
accuracy. Initial guided prompt was updated to the new empty-object
authoring API; the natural-language and pause prompts were retained from
the previous evaluation. No approval, sandbox or execution-contract
boundary was relaxed. Do not deploy this experimental protocol yet.
Next evaluate larger and genuinely held-out mixed-tool cases, particularly
shell planning and recovery after an observed failed operation. Preserve
no-replay guarantees and explicit step boundaries.

Focused regression: 177 passed. Source backups, test programs and logs:
reports/jarvis-runtime-upgrade/constrained-plans-20261213-012749/.
