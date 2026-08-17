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
  [--catalog FILE] [--runners-toml FILE] [--configured-only] [--offline] --json

livepeer-roboflow search \
  [--task TASK] [--feature FEATURE] [--transport TRANSPORT] \
  [--provider PROVIDER] [--capability CAPABILITY] [--offering OFFERING] \
  [--configured-only] [--catalog FILE] [--runners-toml FILE] [--offline] --json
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
read-only SDK discovery request. It never selects a runner, performs an
application request, reserves work, or starts payment. Its stable states are
`not_configured`, `configured_unverified`, `discovery_ready`,
`execution_ready`, and `externally_blocked`. Unsupported Python or a missing or
incompatible SDK is `externally_blocked` even when gateway configuration is
absent; `not_configured` is reserved for an available SDK with no credential.
Historical route-observation output remains a diagnostic/evidence surface only;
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
livepeer-roboflow run PACK --source SOURCE --duration SECONDS \
  --provider endpoint --json

livepeer-roboflow run-session PACK --source SOURCE --duration SECONDS \
  --provider endpoint --json

livepeer-roboflow run --workflow workflow.json \
  --input prompt='"Reply with OK."' --input provider='"runner"' \
  --provider runner --max-cost-usd 0 --recorded-local --json

livepeer-roboflow status SESSION [--sessions-root ROOT] --json
livepeer-roboflow events SESSION [--tail N] --json
livepeer-roboflow events SESSION --follow --timeout SECONDS \
  [--poll-interval SECONDS] --json
```

The production provider is `endpoint` or `gateway_sdk`. `run` retains an
`endpoint` default for compatibility, but agents must pass the selected
provider explicitly. The `runner` provider is an explicit T0/T1 development
path for supported packs/capabilities against an already-running service.
No command cross-falls back. For `meeting-memory` on `runner`, the CLI caps
effective `max_fps` to one vision frame per requested session window and
reports the requested and effective values in `budgets`. The runner path
accepts `--max-cost-usd 0` as an explicit non-paid ceiling; `endpoint` and
`gateway_sdk` reject zero because they are production payment paths.
For finite meeting-memory sources, Decision 012 also selects the one-call
`bounded_http_at_eof` audio mode, labeled
non-recorded/self-hosted/T1/T2-ineligible. Live sources remain streaming-only
through a production provider.

`run --workflow` is mutually exclusive with `PACK`. It accepts only declared
workflow inputs as repeatable `KEY=JSON_VALUE`, requires an explicit provider
and its appropriate cost field, and rejects fixed/linked provider mismatches. Validation uses
the installed stock Roboflow parser before provider construction. The finite
run persists workflow/result hashes, input hashes, bounded usage, provider
metadata, events, artifacts, status, and search without persisting input values
or provider secrets. Static catalog compatibility is authoring metadata;
production gateway execution performs live discovery inside the command.
The shown command is the public, clean-installed M4 T0/T1 harness: it uses the
shipped deterministic fixture and is always recorded, non-paid, and
T2-ineligible. It is not a production fallback. The CLI does not accept
credentials, signer data, or observations in workflow JSON.

The production finite `gateway_sdk` syntax uses `--provider gateway_sdk
--max-price-wei INTEGER --timeout-seconds DECIMAL`. The native integer is the
required command-wide authorization budget. Discovery and candidate iteration
retain SDK order. The SDK signer receives the exact integer padded per-unit
rate; every signer request reserves one ledger tick, shared across all
candidates, and the next over-budget tick is rejected before signer I/O. SDK
challenge and refresh behavior is unchanged. Every run outcome includes a cost
object with cumulative native authorization, unknown payment when the SDK
cannot determine settlement, and no invented USD actual. Decision 020 governs.
Gateway failures retain the sanitized failure stage/code, public SDK class and
status, observed candidate and signer-ledger evidence, and explicit unknown
states for counts or cost values the SDK boundary did not expose.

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
  [--capability ID] [--offering ID] [--catalog FILE] [--offline] --json

livepeer-roboflow analyze IMAGE --provider endpoint \
  [--capability ID] [--offering ID] [--catalog FILE] [--offline] --json

livepeer-roboflow analyze IMAGE --provider runner \
  --max-total-units 1 [--runners-toml FILE] --offline --json
```

Use direct helpers for one input and one capability result. Use a workflow
session when timing, multiple capabilities, durable artifacts, or search
matter.

`analyze --provider runner` accepts exactly one raster image, at most 512
pixels per side and 1 MiB. It does not invoke discovery or start a container.
The result is non-paid and T2-ineligible.
