# Release notes · 2026-12-15 development snapshot

This snapshot incorporates the latest local engine implementation, terminal interface, and recovery improvements. It is a development release, not a full reliability certification.

## Highlights

- Turn-scoped independent conversation feedback during model and tool execution.
- Durable encrypted typed-chat reply recovery and duplicate request-ID protection.
- Native WebRTC graph safeguards, VAD-confirmed native interruption gate, and software fallback.
- Trace summary caching, coalesced voiced-sample checkpoints and low-space download protection.
- Orbit 2.9 preview with guided setup, recovery exercises, sound lab and accessibility options. Real setup is separately implemented in install.sh.
- Source-only Hugging Face transfer helper and explicit pinned model-asset download helper.

## Evidence from the development machine

Earlier focused test suites produced 688 passing regression executions across overlapping suites; the conversation feedback gate subsequently passed 231 tests. Those are historical measured runs, not a claim that every test in the current repository passes. The isolated agent benchmark completed 65 of 100 planned cases, passed 47 (72.3%), and covered 40 task families. A virtual WebRTC test measured 12.73 dB echo reduction and 3.12 dB near-end signal reduction, narrowly missing the project targets. Physical speech interruption and a fresh GPU-stack install remain unverified.

A live feedback task emitted five progress messages before its final reply, with the first at about 1.62 seconds. The task ultimately reported partial verification. The live UI event feed and truly independent full-duplex conversation during tool execution remain open issues.

## Source boundary

This checkout excludes developer session state, local diagnostic reports, personal recordings, logs, credential material, caches, partial model downloads, and externally linked runtime data. Some historical documentation is omitted rather than republished with private machine information. Existing Git history is preserved. The source snapshot is suitable for review in the existing access-controlled repository; it is not an authorization to make private history public.

Model weights and private voice repositories are separately managed. No project redistribution license has been chosen.

## Release checkout validation

The renamed source checkout passed 34 Orbit 2.9 tests, 25 installer and storage tests, and 158 focused backend tests (217 test executions). The real installer read-only preflight and the full five-unit service template/import/model-path preflight also passed against provisioned runtimes. No service was installed or restarted during this release check. Full installation on a new GPU host remains unverified.
