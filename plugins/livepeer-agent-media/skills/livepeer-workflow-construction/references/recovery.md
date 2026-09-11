# Product-Surface Recovery

Recover through the installed CLI, not repository internals.

## First Response

1. Capture the exit code and complete redacted JSON envelope.
2. Confirm `schema_version`, `command`, `ok`, `result`, `error`, and
   `error_code` when present.
3. Use the scalar `error`, top-level `error_code`, and any command-specific
   `result` or `suggested_fix` fields to choose the next step.
4. Retry only after relevant state changes.

## By Layer

### CLI/bootstrap

Use `references/installation.md`. If the plugin lacks both an installed Python
package and a discoverable packaged wheel, report an incomplete plugin bundle.

### Discovery

Run `blocks --json` again, then `describe-block BLOCK_TYPE --json` for the
selected discriminator. If the needed block is absent or non-executable, return
that catalog fact instead of guessing a replacement.

### Authoring/validation

Rebuild from a shipped resource or validate the edited workflow path. Report
the JSON pointer/path supplied by the error and keep provider setup out of
static validation.

### Provider

For endpoint failures, report the missing endpoint access named by the
envelope or command result. For `gateway_sdk`, confirm configured Gateway SDK
access; if the user requested `--max-price-wei`, the installed SDK must support
spend controls. Do not switch providers without an explicit user choice.
Reserved Gateway connection failures can use `gateway_session_`-prefixed codes;
`gateway_connection_unavailable` names a connection family the installed SDK
cannot execute, including the deferred families. Report the fact; do not add
block-level protocol code around it.

### Capability bundles and plugins

`capability_bundle_missing` means no loaded bundle serves the block's
capability: install or enable the plugin capability hook.
`capability_driver_unbound` marks a loaded bundle with no executable driver
factory. `workflows_plugin_import_failed` means `WORKFLOWS_PLUGINS` names a
module that is not importable in this environment. Fix the installation or
configuration; do not vendor replacements.

### Source

If source normalization fails, run
`livepeer-roboflow resolve-source SOURCE --preflight-only --json` and follow
`error_code` plus `suggested_fix`.

Use direct media directly with `stream` when the source is already a native
file, direct HTTP media, HLS, RTSP, or RTMP URL. Use
`resolve-source --materialize` only for finite platform pages such as YouTube
VOD, then pass `result.plan.video_uri` to a stock host. Use the optional
live-media application for supported combined-rendition live pages; Twitch
live is the supported manual V1 target. YouTube live pages that expose only
separate audio/video renditions are a documented V1 limitation. If a
recognized platform page reports `source_resolver_unavailable`, install the
exact action from `suggested_fix`, for example
`Install the platform extra: roboflow-livepeer-blocks[platform]`.

Do not add source or capture blocks to bypass the error. Do not put source
policy, credentials, headers, resolved URLs, providers, budgets, sessions, or
evidence fields into workflow JSON.

## Product Bug Report

If CLI help and structured errors do not expose a safe next action, stop and
record:

- user task
- plugin and CLI version
- exact command with secrets removed
- exit code and redacted JSON
- expected product-surface action
- ambiguity or missing recovery data

Do not inspect source code to rescue an installed-product workflow task.
