# Independent conversation and managed jobs

Explicit workspace_process jobs already run outside the conversation's
inference/speech lifetime. This stage hardens that boundary.

- A job reserves the same exclusive workspace lock used by file operations
  and terminal execution before it is accepted. Ownership transfers to its
  worker. Foreground work cannot enter the workspace concurrently.
- Conflicting operations fail within a bounded 150 ms lock admission
  window instead of stalling a new conversation behind a long command.
  The tool reports the blocker; no operation was dispatched.
- A reservation is released on failed startup, invalid cwd, cancellation
  and terminal receipt completion. It does not relax the existing sandbox.
- Every local owner turn gets a bounded, active-first projection of jobs
  for its exact history scope, independent of the most recent task.
  The model may inspect status/output or request stop through native tools.
  No job is restarted or cancelled merely because a new conversation begins.
- Activity telemetry adds background_jobs with ID, status and duration;
  no command, goal, stdout or private reasoning is exposed by that field.
- Durable receipts remain authoritative across a restart. Live stdout
  remains ephemeral. A running job is not a completed user goal.

Limits: one managed workspace job; one exclusive mutable workspace;
no concurrent autonomous LLM planner; no automatic detached execution of
ordinary terminal commands; no unsolicited completion speech. The model
must select workspace_process to detach a long operation. Explicit stop,
deadline, or process shutdown still terminates the managed process.
Foreground ASR/LLM/TTS cancellation is unchanged. No UI changes.
