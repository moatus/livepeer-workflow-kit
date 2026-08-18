# CLI Contract

Use the installed `livepeer-roboflow` entrypoint. Add `--json` to every
agent-driven command.

## Contents

- Output and exit codes
- Discovery
- Source and environment checks
- Authoring
- Execution and observation
- Artifact retrieval
- Direct tasks

## Output

Finite commands return:

```json
{
  "schema_version": "livepeer.cli.v1",
  "command": "status",
  "ok": true,
  "result": {},
  "error": null
}
```

Older top-level result fields may also appear for compatibility. Treat
`result` as authoritative. Output is recursively secret-redacted.
Finite `--json` commands isolate dependency logging and publish exactly one
`livepeer.cli.v1` document to stdout. A stock workflow wrapper is unwrapped
only when its bounded Python cause/context chain contains the kit's validated
structured `FiniteWorkflowError`; arbitrary workflow exception text,
tracebacks, URLs, bodies, headers, and attributes are never serialized.

Exit codes:

- `0`: success
- `1`: operational failure represented by `error`
- `2`: usage error; when `--json` is present, the error is still JSON

`events --follow --json` emits one NDJSON object per record:

```json
{
  "schema_version": "livepeer.cli.event.v1",
  "command": "events",
  "ok": true,
  "sequence": 7,
  "session_id": "session-id",
  "event": {},
  "error": null
}
```

Use a finite `--timeout`; reconnect from the last observed sequence when
appropriate.

## Discovery

```bash
livepeer-roboflow capabilities \
  [--catalog FILE] [--configured-only] [--offline] --json

livepeer-roboflow search \
  [--task TASK] [--feature FEATURE] [--transport TRANSPORT] \
  [--provider PROVIDER] [--capability CAPABILITY] [--offering OFFERING] \
  [--configured-only] [--catalog FILE] [--offline] --json
```

Prefer `--configured-only` before execution. Search by task/feature first,
then constrain transport/provider only when required. Without `--catalog`,
credentialed endpoint discovery is live and read-only; use `--offline` when
network discovery is not intended.

## Source and Environment

```bash
livepeer-roboflow resolve-source SOURCE --json
livepeer-roboflow doctor [PACK] --source SOURCE --provider PROVIDER --json
```

`doctor` without a pack checks the global environment, binaries, adapter
requirements, templates, and provider authentication. With
`--provider gateway_sdk`, it validates Python/SDK availability and parses one
credential origin locally. Add `--network-discovery` only to authorize a
read-only SDK discovery request. It never performs an application request,
reserves work, or starts payment. Its stable states are
`not_configured`, `configured_unverified`, `discovery_ready`,
`execution_ready`, and `externally_blocked`. Unsupported Python or a missing or
incompatible SDK is `externally_blocked` even when gateway configuration is
absent; `not_configured` is reserved for an available SDK with no credential.
Historical route-observation output remains a diagnostic surface only;
it is not part of current execution onboarding and is never a `run` input.

## Authoring

```bash
livepeer-roboflow build SOURCE --output workflow.json --json
livepeer-roboflow validate TARGET --json
```

`SOURCE` may be a pack ID, golden resource ID, or path accepted by the
installed resource index. `TARGET` may be a workflow JSON path or pack.

Retained discovery/export helpers:

```bash
livepeer-roboflow list --json
livepeer-roboflow eject PACK --output workflow.json --json
```

## Execution and Observation

```bash
livepeer-roboflow run PACK \
  --provider endpoint --json

livepeer-roboflow run --workflow workflow.json \
  --input prompt='"Reply with OK."' \
  --provider gateway_sdk --max-price-wei POSITIVE_INTEGER --json

livepeer-roboflow status SESSION [--sessions-root ROOT] --json
livepeer-roboflow events SESSION [--tail N] --json
livepeer-roboflow events SESSION --follow --timeout SECONDS \
  [--poll-interval SECONDS] --json
```

The production provider is `endpoint` or `gateway_sdk`; agents must pass the
selected provider explicitly when a workflow contains Livepeer blocks. No
command cross-falls back.

`run --workflow` is mutually exclusive with `PACK`. It accepts declared
workflow inputs as repeatable `KEY=JSON_VALUE`, requires the selected provider
when Livepeer blocks are present, and validates with the installed stock
Roboflow parser before provider construction. Pack execution resolves the pack
to its shipped workflow JSON plus pack default inputs, then uses the same
executor.

The production finite `gateway_sdk` syntax uses `--provider gateway_sdk
--max-price-wei INTEGER --timeout-seconds DECIMAL`. The native integer is the
required command-wide authorization budget. Discovery and candidate iteration
retain SDK order. The SDK signer receives the exact integer padded per-unit
rate; every signer request reserves one ledger tick, shared across all
candidates, and the next over-budget tick is rejected before signer I/O. SDK
challenge and refresh behavior is unchanged. Every run outcome includes a cost
object with cumulative native authorization, unknown payment when the SDK
cannot determine settlement, and no invented USD actual. Decision 020 governs.
Gateway failures retain sanitized failure stage/code, public SDK class/status,
and explicit unknown states for counts or cost values the SDK boundary did not
expose.

## Artifacts

```bash
livepeer-roboflow artifacts list SESSION --json
livepeer-roboflow artifacts get SESSION ARTIFACT --output PATH --json
```

Artifact lookup is manifest-only and traversal-safe. A retrieved artifact must
have a manifest checksum and the command must verify it.

## Direct Tasks

```bash
livepeer-roboflow transcribe AUDIO --provider endpoint \
  [--capability ID] [--offering ID] --json

livepeer-roboflow analyze IMAGE --provider endpoint \
  [--capability ID] [--offering ID] --json
```

Use direct helpers for one input and one capability result. Use a workflow when
multiple capabilities or reusable portable JSON matter.
