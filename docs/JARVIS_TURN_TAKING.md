# Phase-aware real-time turn taking

The managed speech turn previously set the compatibility playback latch before
inference and used its RMS echo detector even while no speech had been
submitted. The new lease distinguishes thinking (reserved, no playback
submission yet) from audio_possible (a speech segment is about to reach TTS).
The existing latch and UI API remain compatible. /stats adds speech_turn
with phase, turn ID and quiet interruption count.

During the quiet phase, the existing FireRed decision is consumed once per
capture frame. After 160 ms of fresh quiet, 240 ms of sustained speech can
supersede the foreground turn. These are sample-duration thresholds, not
physical end-to-end measurements. No additional VAD, model request or
phrase classifier is used. The bounded pre-roll contains the short quiet
lead and preceding speech frames; the ordinary capture loop adds the
triggering frame once. Typed turns, microphone mute, caption mode,
Mic Lab recording, backchannels and disabled VAD/barge-in exclude this gate.

The existing turn identity and cancellation event fence the handoff and the
first possible speech submission. A stale onset cannot stop a newer lease.
Once /say may be submitted, the legacy RMS echo guard remains authoritative.
No candidate audio is considered acoustic playback; the new phase is a
conservative possible-audio marker, NOT measured speaker activity.
VAD silence with no capture cannot release a reserved foreground latch.

Foreground model inference and synchronous workspace operations are still
cancellable by an interruption. An explicitly managed workspace_process job
has its own cancellation signal and continues independently; interruption
does not authorize new actions, automatically detach synchronous work or
restart a task. Existing verification, tool approvals and job bounds remain.

This is quiet-phase interruption, not verified full-duplex AEC. The existing
speech-phase echo detector still has acoustic limitations. Physical microphone
and speaker testing is required before claiming interruption latency,
echo suppression or reliable simultaneous talk-over. No UI source changes.
