# Coding-agent architecture references

Reviewed on December 13, 2026 to guide Starlight Engine maintenance. These are patterns to compare with Starlight's implementation, not a claim of feature parity.

## Generic execution and honest results

[Pi's shell tool](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/bash.ts) starts an operating-system shell with an explicit working directory, streams output, handles cancellation and tracks actual exit status. This supports Starlight's generic host command and file tools instead of canned Python-clock, HTML-clock or application-specific task handlers. Nonzero exits, signals and missing output must remain visible to the agent.

[Codex's process manager](https://github.com/openai/codex/blob/main/codex-rs/core/src/unified_exec/process_manager.rs) distinguishes a resumable process from a completed command and associates output, process identity and terminal state. Starlight's command lifecycle should likewise preserve session identity, collect later output without relaunching the command and clean up only processes owned by the relevant operation.

## Approval flow and UI state

[OpenCode's permissions documentation](https://github.com/anomalyco/opencode/blob/dev/services/site/src/docs/content/permissions.mdx) defines explicit allow, ask and deny rules over actions/resources. For Starlight, the owner-selected Ask/Full setting and a usable approval UI must describe the actual execution path. A pending action is a pending action; a setting saved to disk is not proof that its runtime effect occurred.

## Starlight decisions

The canonical CLI and dashboards share the running provider/configuration APIs. Current selection, a running task's frozen provider and historical request metadata are separate. Generic host tools execute on the owner's connected OS with the existing privilege boundary. UI polling never replays a lost action. Explicit tests and live receipts provide evidence for behavior; labels and expected outputs alone do not.
