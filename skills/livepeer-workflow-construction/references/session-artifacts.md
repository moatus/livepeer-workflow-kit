# Sessions, Events, Artifacts, and Search

Use these readers only when a command returns a session identifier or when
inspecting previously created artifacts.

## Lifecycle

Capture the returned session ID, then inspect:

```bash
livepeer-roboflow status SESSION --json
livepeer-roboflow events SESSION --tail 100 --json
livepeer-roboflow artifacts list SESSION --json
```

Use bounded follow mode for live progress. Do not treat the process returning
or a transcript string as proof of completion.

Expected terminal states distinguish completed, degraded, failed, cancelled,
and budget-exceeded behavior. A degraded session must name each missing
degradable artifact; a missing fail-required artifact is a failure.

## Events

Events are runtime-owned:

- the runtime overwrites foreign session IDs
- durable order/sequence is authoritative
- media timing uses the shared source timebase
- capability, payment, usage, budget, artifact, and failure events remain
  inspectable after execution

Preserve unknown event types. Filter for presentation, not storage.

## Artifact Manifest

List artifacts through the manifest. Retrieve by manifest name:

```bash
livepeer-roboflow artifacts get SESSION NAME --output ./NAME --json
```

Verify:

- artifact name matches the requested manifest entry
- required/degrade policy is present
- size and SHA-256 are present
- retrieved checksum matches
- path traversal or unmanifested paths are rejected

Do not reach directly into a session directory when the CLI cannot retrieve an
artifact. That is a product-surface bug.

## Usage, Payment, and Budgets

Before declaring success, check that paid capability calls expose usage and
payment metadata and that the session stayed within its requested bounds. A
budget cancellation must be visible in state/events rather than inferred from
duration.

## Search

Search documents derive from durable session outputs and events. Report result
count, relevant document IDs/types, and the session scope. Do not substitute a
human summary for persisted search records when search was requested.
