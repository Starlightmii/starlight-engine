# Settings and live dashboard data

The running voice service is the authority for provider selection and voice settings. Settings screens and CLI commands must read the same state and verify the same acknowledgements.

## Operator commands

```bash
starlight status --json
starlight provider status --json
starlight provider use cloud
starlight provider use local
starlight provider use both
starlight provider key cloud
starlight provider test cloud
starlight "Check whether VLC is installed. Do not open it."
```

`provider key` uses a private prompt. Blank input retains a key; `--clear` explicitly removes it. A credential belongs to its exact API base. Configuration/status reads do not issue an inference request. `provider test` is an explicit, bounded native-tool protocol check and executes no host tool.

`both` means cloud first, with local fallback before tools or, in Full host mode, after passive observations only. It never automatically changes providers after an attempted effectful operation. Natural-language requests, `chat` and the `llm-chat` compatibility alias use the same selected-provider path.

## What the dashboard reports

| Value | Meaning | Source |
| --- | --- | --- |
| Configured route/model | Selection for the next task | `/providers.configured` and saved configuration |
| Running task model | Frozen selection of that in-progress task | `/providers.running_tasks` or `/activity.active` |
| Last request | Historical request, time and outcome | `/providers.last_request` |
| Reported model | Model identifier returned by the upstream API, when supplied | `last_request.reported_model` |
| Connection check | Result for the exact saved endpoint/model/key | `providers.local.last_test` or `providers.cloud.last_test` |
| Resource readings | Recent measured samples, with age | `/stats`, `resource_sampled_at`, `resource_age_s` |

Changing the configured route must update the current dashboard selection even if an old task is still running. That task keeps its original identity in the running-task view. Historical metrics retain their timestamps and must not be relabeled as measurements from the newly selected model.

The web provider feed polls every two seconds and marks unrefreshed data stale after six seconds. Responses carry `telemetry.instance_id`, `generated_at` and `sequence`. Clients reject superseded reads, handle a new runtime instance, and preserve unsaved editor fields while refreshing the live summary. Telemetry JSON responses use `Cache-Control: no-store`.

A saved configuration is not proof of a working upstream service. Authentication failures, rate limits, unavailable model IDs, unsupported native tools and timeouts remain visible. The model catalogue alone is also insufficient evidence of a successful inference request.

## Save and persistence contract

Provider writes use `/providers/config`; explicit tests use `/providers/test`. Ordinary voice settings use `/config`. Each write obtains a current control token from `/permissions`. No client automatically resends a mutation after a lost response.

Requests are validated before changes. Runtime preferences are saved atomically only for settings whose actual values were acknowledged. External endpoint, persona and wake-word stores keep their own ownership. The configuration response reports `ok`, `status`, `changed` and `persisted`; partial errors remain errors even if some other requested values succeeded.

The microphone's mute state is a fenced, expiring lease rather than a restart-persistent preference. TTS voice enable/disable is an operational service control. Speaker verification needs an enrolled voice and a loaded verifier; the UI must not show it enabled when those prerequisites are missing. GSV Lite streams internally and does not offer the legacy global streaming-mode switch.

## Runtime boundaries

Provider selection is frozen for a task. ASR endpoint/protocol selection is frozen for a capture generation and changes at the next safe stream start. A previous worker must release its resources before a replacement opens. Endpoint edits must change the actual request destination as well as the displayed label.

Do not restore environment defaults over an explicit saved owner preference. A malformed saved preference file must produce a diagnosable error instead of silently choosing a plausible but unrelated default.
