# Live failure triage — ArchSTAR, December 12, 2026

Scope: recent voice loop, ASR, LLM, speech output, and dashboard health
events, roughly 21:00–21:35 IST. Log lines can describe the same attempt;
their counts are not unique failed tasks. Raw transcripts were not copied
into this report.

| Finding | Evidence | Repair |
|---|---|---|
| ASR decoder wedge before recovery | HTTP 503/504, live disconnects, and timeouts. The stalled service reported ready with 259 queued jobs and no active stream. | The targeted ASR restart from the preceding incident picked up the decoder-cancellation fix. After ready, no new server timeout was observed in this window. Nine of ten live finals returned text; the one empty finished in 29 ms without transport or server failure. No additional ASR restart. |
| Timeout looked like empty microphone input | The voice loop turned service transport exceptions into an empty text string after a 60-second wait. | The current file-ASR client limits a fallback request to a 12-second socket timeout; backend errors are explicit and map to a dashboard outage alert, not the empty-transcript alert. If the watchdog fallback finds ASR still unavailable after its short readiness check, it releases the turn rather than queuing another request. |
| Terminal clock routed through the wrong tool | A tool attempt ran tty-clock through a noninteractive sandbox with TERM unknown. The TTS log repeated the tool error; it did not show a broken TTS synthesizer. | Review routes explicit clock-opening requests to the existing permission-checked terminal application path, not the command sandbox. Verified the real installed tty-clock renders in a PTY. No arbitrary terminal commands were promoted to host execution. |
| Doctor showed failed ASR as warming | Readiness returns HTTP 503 with a structured reason; dismissing its body lost the difference between startup and decoder failure. | Decode the readiness response and render the actual state rather than guessing. |
