---
name: livepeer-workflow-construction
description: Discover, build, validate, run, and recover Livepeer media workflows through the installed livepeer-roboflow JSON CLI. Use for file, URL, RTMP, device, screen, microphone, or browser media; direct transcription or image analysis; portable Roboflow workflow authoring; supervised sessions; and retrieval of events, artifacts, usage, and search results.
---

# Livepeer Workflow Construction

Operate the installed product surface. Keep every task centered on:

```text
input + workflow + session = events + artifacts + search
```

Use `livepeer-roboflow` from `PATH`. If it is absent and this skill came from
the plugin, use the plugin's `scripts/livepeer-cli` launcher. Read
`references/installation.md` only when CLI discovery fails. Never require or
inspect a source checkout to finish a user task.

## Guardrails

- Use CLI verbs with `--json`; consume the JSON contract instead of scraping
  human output or importing product internals.
- Keep portable Roboflow workflow JSON source-agnostic. Video enters through a
  standard workflow image input. The supervised runtime owns source resolution,
  audio ingest, shared timing, budgets, events, artifacts, and search.
- Never add an in-graph media source or audio-capture block.
- Never edit or import a Roboflow fork/reference checkout as the product path.
- Never start model containers. Use configured remote capabilities or an
  explicitly selected, already-running self-hosted service.
- Never silently switch providers. `endpoint` and `gateway_sdk` are explicit
  production choices with different credentials. `runner` is an explicit,
  no-payment T0/T1 development choice and never receives T2 credit.
- Treat browser capture as T4 human acceptance. Use files, URLs, or
  agent-published RTMP for automated work.
- Do not start an MCP server. The local CLI is the agent API.
- Never print, persist, or return credentials.

## Intake

Infer what is already clear. Before a paid or long-running call, establish:

1. Desired output: transcript, image analysis, workflow, session artifacts, or
   a combination.
2. Source URI/path and whether it must be live.
3. Provider (`endpoint` or `gateway_sdk` for production, or `runner` for
   bounded self-hosted development) and available credentials/service URL.
4. Duration, budget, and artifact expectations.

Do not force a capture wizard for a usable file, URL, RTMP URL, image, or audio
path. When capture mode is genuinely missing, enumerate the installed adapter
registry from global `doctor --json`; present only viable choices. Use
`capabilities --json` separately for compute discovery. Do not reduce the
registry to two legacy capture paths.

Ask one compact question only when a user choice or external action is
required. Browser UI setup always requires a human and must be labeled T4.
Credentials may be requested only when they are absent from the environment.

## Agent Loop

Follow this order for workflow sessions:

1. Run `capabilities --json` or filtered `search --json` to select a configured
   capability, transport, and explicit provider.
2. Run `resolve-source SOURCE --json` to identify the adapter and preflight its
   lifecycle. Use the returned normalized source; do not guess internal URLs.
3. Run `doctor [PACK] --source SOURCE --provider PROVIDER --json` before paid
   or live execution.
4. Run `build SOURCE --output workflow.json --json`, then
   `validate workflow.json --json`. Treat `SOURCE` as a pack, golden workflow,
   or workflow path accepted by the installed resource index.
5. Run `run-session PACK --source SOURCE --provider PROVIDER --json`.
6. Poll `status SESSION --json`; use `events SESSION --tail N --json` or
   bounded `--follow` for progress.
7. Run `artifacts list SESSION --json`, then retrieve named outputs with
   `artifacts get SESSION ARTIFACT --output PATH --json`. Verify the returned
   checksum.

Use `run` when pack execution does not need a separately managed session.
Prefer `run-session` whenever durable events, artifacts, budgets, or search
matter.

For a one-shot task, use the direct helpers instead:

```bash
livepeer-roboflow transcribe AUDIO --provider endpoint --json
livepeer-roboflow analyze IMAGE --provider endpoint --json
livepeer-roboflow analyze IMAGE --provider runner \
  --max-total-units 1 --offline --json
```

Select capability/offering filters from discovery results when the task needs
a specific feature. Do not hardcode a model name when discovery can choose it.
Use `runner` only when the user explicitly selected self-hosted development;
it resolves an already-running URL from `runners.toml` and does not prove
Livepeer routing, payment, settlement, or T2 readiness.

Read `references/cli-contract.md` for exact options and JSON envelopes.

## Source Selection

Prefer the simplest agent-drivable source:

- local recording: file path or `file://`
- remote recording/stream: HTTP(S), HLS, RTSP, or RTMP pull URL
- managed local capture: installed screen, microphone, device, or command
  adapter when its doctor checks pass
- automated live publish: have the agent drive ffmpeg into an RTMP listener,
  then use the resolved listener source
- browser capture: use only for T4 human acceptance

Run `resolve-source` even when the mapping seems obvious. The adapter registry
owns requirements, listener startup/lease, normalized playback URI, audio tap,
timebase, and cleanup. Read `references/source-adapters.md` for selection and
external-action rules.

## Authoring

Start from a shipped pack or golden workflow. Use `build` to materialize an
editable workflow and `validate` before execution. Compose task-named
capability blocks over standard image inputs; keep source, provider, output
root, and session values as runtime parameters.

Read `references/authoring-cookbook.md` when changing topology or creating a
workflow pattern. Do not hand-copy legacy source blocks or use raw repo
scripts.

For the bounded scalar canary, start from `text-completion-single-block`. Run
it only through `run --workflow` with repeatable declared
`--input KEY=JSON_VALUE`, an explicit `--provider`, and
the provider's cost flag. This executor is the M5 bounded one-block
text-completion canary, not a general arbitrary-workflow executor. The
`roboflow_livepeer_blocks/livepeer_text_completion@v1` block delegates to the
capability adapter; never add SDK, signer, payment, discovery, reservation, or
session nodes to the graph. Gateway discovery and selection are owned by the
single `run --workflow` command, not authored into the graph.
The packaged CLI configures stock Roboflow's workflow-only plugin runtime and
disables its release-version lookup before validation or graph compilation.
Both the installed `livepeer-roboflow` command and
`python -m livepeer_roboflow` establish the bundled stock-workflow plugin
before importing the CLI or Roboflow engine. Do not require users to export
hidden `WORKFLOWS_*` variables.
For a reproducible offline T0/T1 execution, use the public `--recorded-local`
mode only with `--provider runner --max-cost-usd 0`. It uses the shipped
deterministic fixture, is recorded and T2-ineligible, and never substitutes for
a production route.
For production, use the standalone command with `--provider gateway_sdk`, the
required command-wide native budget `--max-price-wei INTEGER`, and the bounded
`--timeout-seconds`. One exact ledger spans every SDK signer request and
candidate and rejects only the next over-budget tick before signer I/O. SDK
discovery order, challenges, refresh, and metered ticks otherwise retain SDK
behavior. Do not create or request route, identity, prior-attempt, or
charge-clearance files. USD actual remains unknown without authenticated
PymtHouse usage (Decision 020).

## Results and Recovery

Finite JSON commands return `livepeer.cli.v1` envelopes. Check `ok`, then use
`result`; on failure, preserve `error` and follow its `actions`. Event follow
mode emits `livepeer.cli.event.v1` NDJSON. Exit code `1` is an operational
failure; `2` is a usage error.

Do not work around a missing product surface with source-tree knowledge. Use
CLI help, structured errors, session events, and artifact metadata. If those
cannot explain or recover the task, report a product-surface bug with the
command, redacted envelope, session ID, and expected next action.

Read:

- `references/recovery.md` for layer-by-layer recovery.
- `references/session-artifacts.md` for events, manifests, checksums, usage,
  payment, and search.
- `references/provider-capabilities.md` for discovery and auth boundaries.

## Handoff

Return:

- selected adapter, capability, transport, and provider
- workflow/pack identifier and materialized workflow path when built
- session ID and final state
- event count and relevant event types
- artifact names, output paths, and verified checksums
- usage/payment/budget result
- search result summary when requested
- any remaining external action, clearly labeled T4 or credential provisioning

Never claim success from a transcript snippet alone. The session lifecycle,
event stream, required artifact manifest, checksums, and budget state are the
durable proof.
