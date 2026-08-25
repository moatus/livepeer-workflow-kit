# Livepeer Workflow Kit

This repository is the canonical Workflow Kit product repo: a stock Roboflow
Workflows application with Livepeer capability blocks installed as an additive
plugin.

The product has two supported execution hosts:

```text
finite inputs + workflow [+ Livepeer runtime options]
  -> stock Roboflow ExecutionEngine
  -> standard Roboflow outputs

video source + workflow [+ Livepeer runtime options]
  -> stock Roboflow InferencePipeline
  -> prediction JSON Lines
```

Livepeer runtime setup is conditional. Native-only Roboflow graphs validate and
execute without provider flags, credentials, budgets, or Livepeer runtime
construction. Mixed graphs use one injected `LivepeerRuntime` behind normal
Roboflow block initialization parameters. The public provider choices are
exactly `endpoint` and `gateway_sdk`.

## Quick Start

Install from this checkout:

```bash
python3 -m pip install -e .
python3 -m livepeer_roboflow blocks --json
python3 -m livepeer_roboflow build text-completion-single-block --output workflow.json --json
python3 -m livepeer_roboflow validate workflow.json --json
```

Run a finite workflow:

```bash
python3 -m livepeer_roboflow run --workflow workflow.json \
  --input prompt='"Reply with OK."' \
  --provider endpoint \
  --json
```

Run a video workflow through stock `InferencePipeline`:

```bash
python3 -m livepeer_roboflow stream --workflow stream.workflow.json \
  --source ./video.mp4 \
  --json
```

Never put provider, credential, budget, session, or source lifecycle settings
in workflow JSON.

## Providers: endpoint and Gateway SDK

Provider choice is a runtime option, not workflow content. The same workflow
or pack runs against either provider:

- `--provider endpoint` uses the HTTP endpoint provider.
- `--provider gateway_sdk` executes through the installed `livepeer-gateway`
  SDK connection adapters.

Gateway SDK credentials come only from the environment, resolved through
public SDK APIs. Configure exactly one credential origin: the composite
`LIVEPEER_GATEWAY_TOKEN`, or decomposed signer/discovery fields — never both.
Product code never decodes or retains token contents.

```bash
livepeer-roboflow doctor meeting-memory --provider gateway_sdk  # preflight
livepeer-roboflow run meeting-memory \
  --provider gateway_sdk \
  --max-price-wei 1000000000000000 \
  --input image='"/absolute/path/to/frame.png"' \
  --input video_metadata='{"source":"sample"}' \
  --json
```

Add `--max-price-wei POSITIVE_INTEGER` only when the caller wants a hard
cumulative native spend ceiling; absence means SDK execution bounded by
account allowance and the selected timeout.

## Workflow Packs

Packs are portable, source-agnostic Roboflow workflow graphs shipped with the
kit: `meeting-memory`, `auto-clipper`, and `highlight-extraction`. A pack runs
by name through the same finite host as any workflow JSON:

```bash
livepeer-roboflow list --json
livepeer-roboflow run meeting-memory \
  --provider endpoint \
  --input image='"/absolute/path/to/frame.png"' \
  --input video_metadata='{"source":"sample"}' \
  --json
livepeer-roboflow eject meeting-memory --output workflow.json  # plain editable JSON
```

Each pack directory under `workflow-packs/` documents its inputs, required
capabilities, and run examples.

## Authoring Loop

Use the CLI as the source of truth:

```bash
livepeer-roboflow blocks --json
livepeer-roboflow describe-block BLOCK_TYPE --json
livepeer-roboflow build PACK_OR_GOLDEN_ID --output workflow.json --json
livepeer-roboflow validate workflow.json --json
livepeer-roboflow doctor [PACK] --provider PROVIDER
livepeer-roboflow run --workflow workflow.json --json
livepeer-roboflow stream --workflow workflow.json --source SOURCE --json
```

Agent-facing authoring guidance lives in the
`skills/livepeer-workflow-construction/` skill (block catalog usage, pack
authoring, provider capabilities, source adapters, and recovery playbooks).

Use `run` for finite inputs, bounded media files, batches, and workflow
verification. Use `stream` for video sources that should be decoded and
scheduled by stock Roboflow `InferencePipeline`. With `stream --json`, stdout
is JSON Lines: prediction records as callbacks arrive, followed by one terminal
summary or one safe error record.

`resolve-source` is optional preflight/normalization for source strings. It does
not own workflow or pipeline execution:

```bash
livepeer-roboflow resolve-source SOURCE --preflight-only --json
livepeer-roboflow stream --workflow workflow.json --source NORMALIZED --json
```

## Optional Live Media

Synchronized meeting media is an optional application above the two stock
hosts. It opens one media source, sends video to stock `InferencePipeline`, and
sends audio either to bounded stock `ExecutionEngine` windows or to an explicit
streaming capability profile. It is not a third core workflow host and it does
not put source capture, credentials, providers, runtime recipes, or transports
inside workflow JSON.

Credential-free local fixture:

```bash
livepeer-roboflow-live-media synthetic-av://aligned video.workflow.json \
  --audio-workflow audio.workflow.json \
  --fake-capability-client \
  --validate-only

livepeer-roboflow-live-media synthetic-av://aligned video.workflow.json \
  --audio-workflow audio.workflow.json \
  --fake-capability-client \
  --jsonl-output events.jsonl
```

`--audio-mode windowed` is the default. True streaming audio is explicit:
`--audio-mode stream --audio-profile PROFILE --audio-capability CAPABILITY`.
`--offline-fixture-host` is a deterministic test helper only; omit it for the
documented fixture path so video runs through stock Roboflow `InferencePipeline`.

## Included

- `roboflow_livepeer_blocks/`: installed Livepeer task blocks and capability
  manifests.
- `livepeer_roboflow/workflow_executor.py`: thin finite stock `ExecutionEngine`
  host.
- `livepeer_roboflow/workflow_pipeline.py`: thin stock `InferencePipeline`
  host.
- `livepeer_roboflow/runtime.py`: the single Livepeer runtime/provider factory.
- `livepeer_roboflow/ingest/`: optional source normalization utilities.
- `livepeer_roboflow_live_media/`: optional synchronized-media composition
  above stock `run` and `stream`.
- `livepeer_roboflow/capabilities/`: capability drivers, registry, and Gateway
  SDK connection adapters.
- `example-workflows/`: portable workflow examples and golden metadata.
- `workflow-packs/`: shipped portable workflow packs (`meeting-memory`,
  `auto-clipper`, `highlight-extraction`).
- `skills/livepeer-workflow-construction/`: agent-facing workflow construction
  skill, mirrored under `plugins/livepeer-agent-media/`.

The normative design record lives in `docs/specifications/` (runtime
convergence in `001`, streaming capability sessions in `004`, synchronized
media ingress in `005`) with authorizing entries under `decisions/`;
`AGENTS.md` is the repository rulebook. `gates/` retains only frozen evidence
referenced by packaging or manifests plus the self-hosted development gate —
history and proof context, not alternate execution products.

## Validation

Offline validation:

```bash
python3 -m compileall -q livepeer_roboflow roboflow_livepeer_blocks
python3 -m pytest -q tests
python3 -m livepeer_roboflow validate workflow.json --json
```

Do not start model containers for tests. Model runners are remote already-running
services, and paid/live provider calls are explicit manual operations.
