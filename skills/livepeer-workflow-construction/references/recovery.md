# Product-Surface Recovery

Recover through the installed product, not through repository internals.

## First Response

1. Capture exit code and the complete redacted JSON envelope.
2. Confirm `schema_version`, `command`, `ok`, and `error`.
3. Follow structured `error.actions` in order when safe.
4. Use `doctor`, `status`, `events`, and `artifacts list` to identify the
   failing layer.
5. Retry only when the action changed relevant state and the operation remains
   within budget.

## By Layer

### CLI/bootstrap

Use `references/installation.md`. If the plugin lacks both an installed Python
package and a discoverable packaged wheel, report an incomplete plugin
artifact.

### Source

Run global doctor and `resolve-source` again. Show installed adapter choices
when no adapter matches. Follow binary/listener/publisher actions. Do not add a
source block or construct internal playback URLs.

### Provider

Run configured capability search and doctor. Preserve missing-auth,
no-offering, no-route, reservation, transport, and cleanup as distinct errors.
Do not switch from `endpoint` to `gateway_sdk` or vice versa.

### Authoring/validation

Rebuild from a shipped resource, validate the materialized JSON, and report the
JSON pointer/path supplied by the error. Do not import a builder from a source
checkout or paste a legacy workflow.

### Session

Use the session ID with status and tail events. Respect terminal states and
budget cancellation. If a process was interrupted, inspect durable state before
starting a replacement session.

### Artifacts/search

Use manifest-only list/get. Missing fail-required artifacts fail the run;
missing degrade-allowed artifacts must be explicit. Reject checksum mismatch,
path traversal, and unmanifested retrieval.

## Product Bug Report

If CLI help, errors, events, and manifests do not expose a safe next action,
stop. Record:

- user task
- plugin and CLI version
- exact command with secrets removed
- exit code and redacted JSON/NDJSON
- session ID, if any
- expected product-surface action
- ambiguity or missing recovery data

Do not inspect source code to rescue a blind evaluator. An evaluator that
cannot recover using the packaged plugin has found a product bug.
