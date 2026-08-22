# 027 Agent Step Capability

Date: 2026-08-22

## Status

Accepted.

## Ruling

Workflow JSON gets one agent capability block, `agent_step@v1`. The block
requests agency with request data, optional context, optional context paths,
an optional response schema, and `require_session`; it contains no harness,
permission, timeout, budget, or provider knobs.

Fulfillment mode is launcher policy:

- `session`: the block raises the public suspension signal. The CLI writes a
  checkpoint and returns a `livepeer.cli.v1` envelope with status and
  `error_code` set to `agent_input_required`, the request payload, optional
  response schema, and a resume token/path.
- `delegated`: the block invokes exactly one selected headless harness adapter
  (`claude`, `codex`, or `opencode`) in a subprocess.
- `auto`: treated as `session` for CLI runs because a CLI run is already
  launched by an agent or operator.

Resume is `livepeer-roboflow resume <token> --input <json or @file> [--json]`.
Each resume injects the response for the pending request id and re-executes the
checkpointed workflow. Later agent steps may suspend again with the same token.
Successful completion removes the checkpoint. Abandoned tokens are retained as
ordinary files under the run working area until the operator deletes them.

All paid gateway calls continue through `LivepeerRuntime`. Completed paid-call
results are memoized in the checkpoint, keyed by a content hash of provider,
driver id, original inputs, and prepared call data. Resume replays memoized
results instead of invoking the paid provider again.

The external plugin lives under `extensions/agent-workflows-plugin`, mirroring
the existing external plugin package shape. It registers blocks through
`WORKFLOWS_PLUGINS` and does not declare Livepeer capability bundles.

Delegated adapters never default to permission bypass. Profiles are
`deny-unlisted` and `workspace-write`; bypass/yolo/skip-permissions/full-access
names are refused. Each harness owns one adapter module plus one registry line,
so adding a fourth harness requires exactly one new module and one registry
entry.

## Consequences

Workflow authors cannot smuggle execution policy into portable workflow JSON.
Launchers can choose interactive agency for agent-present work and delegated
subprocess fulfillment for unattended batch work. Resume correctness is local
and file-backed: no daemon, external session platform, or remote state service
is introduced.
