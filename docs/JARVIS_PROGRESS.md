# Independent progress observer

The universal agent now uses one bounded ProgressPulse per owner turn. It
observes blocking provider requests, native tool execution and final-answer
recovery. The first public update is eligible after two seconds, with at most
two updates per turn and nine seconds between them. Short operations remain
quiet. No tool arguments, tool output, private reasoning or extra model calls
are used for progress. Existing speech queues retain final-answer priority.

The observer has a phase-specific cancellation event and never joins the
speech/log callback from the inference or tool thread. A callback already in
flight may finish after a phase ends; the turn-scoped speech queue rejects
closed, cancelled or superseded progress. The observer does not execute tools,
change permissions, continue tasks automatically or guarantee actual audio.
It does not solve token streaming, acoustic full duplex or independent task
continuation; those require separate integration and live tests.

No UI, model, ASR, TTS or planner configuration changes are part of this patch.
