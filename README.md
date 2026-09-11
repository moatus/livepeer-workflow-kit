# Livepeer Workflow Kit

Build and run stock Roboflow Workflows with optional Livepeer-powered audio,
image, and text blocks. The kit supports:

- finite workflow runs through Roboflow `ExecutionEngine`;
- video workflows through Roboflow `InferencePipeline`;
- direct transcription and image-analysis calls;
- reusable packs for meeting memory, auto-clipping, and highlight extraction;
- optional YouTube VOD materialization and synchronized Twitch live media; and
- Livepeer access through either Open Clearinghouse endpoints or the Gateway
  SDK, when supported by the selected block.

Native Roboflow workflows do not need Livepeer credentials or provider flags.
Workflows containing Livepeer blocks use one runtime selected at launch. Keep
credentials, provider selection, budgets, media-source policy, and session
configuration out of workflow JSON.

## Requirements and installation

Use Python 3.12. Install the base package for workflows and direct media
sources:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e .
livepeer-roboflow version --json
```

Install the optional `platform` extra only when resolving supported public
YouTube or Twitch page URLs:

```bash
python3 -m pip install -e '.[platform]'
```

Media operations may also require `ffmpeg` and `ffprobe`. Run `doctor` for an
exact prerequisite report instead of guessing what is missing:

```bash
livepeer-roboflow doctor --source ./video.mp4 --json
```

## Credential-free authoring loop

List shipped workflows, inspect the installed block catalog, build an editable
workflow, and validate it without network access or provider credentials:

```bash
livepeer-roboflow list --json
livepeer-roboflow blocks --json
livepeer-roboflow describe-block \
  roboflow_livepeer_blocks/livepeer_text_completion@v1 --json
livepeer-roboflow build text-completion-single-block \
  --output workflow.json --json
livepeer-roboflow validate workflow.json --json
```

`describe-block` is the source of truth for a block's inputs, outputs,
supported providers, interface profiles, and pipeline compatibility. Static
`validate` never constructs a provider, spends funds, or accesses the network.

## Configure Livepeer access

Provider choice is runtime configuration. It is never authored into a
workflow. The selected provider must appear in the block's `livepeer.providers`
list; some blocks support both providers and others support only one. There is
no automatic cross-provider fallback.

Create a local `.env` from `.env.example` and fill only the provider you use.
The CLI loads the nearest `.env` without overriding variables already present
in the process. `.env` is ignored by Git; do not put credentials in commands,
workflow files, logs, or generated artifacts.

### Open Clearinghouse endpoint

Set:

```dotenv
LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY=...
LIVEPEER_OPEN_CLEARINGHOUSE_URL=https://loc.cloudspe.com
```

Then preflight and run:

```bash
livepeer-roboflow doctor --provider endpoint --json
livepeer-roboflow run --workflow workflow.json \
  --provider endpoint \
  --input prompt='"Reply with OK."' \
  --timeout-seconds 30 \
  --json
```

### Gateway SDK

Set `LIVEPEER_GATEWAY_TOKEN` in `.env`. The decomposed signer/discovery
settings are an advanced alternative; configure one credential origin, never
both. Check the exact application before the first paid run:

```bash
livepeer-roboflow doctor \
  --provider gateway_sdk \
  --network-discovery \
  --gateway-application APPLICATION \
  --json
```

Run with an optional command-wide native spend ceiling:

```bash
livepeer-roboflow run --workflow workflow.json \
  --provider gateway_sdk \
  --max-price-wei 1000000000000000 \
  --timeout-seconds 30 \
  --input prompt='"Reply with OK."' \
  --json
```

Without `--max-price-wei`, SDK spending is bounded by the account allowance and
timeout. A requested ceiling fails closed if the installed SDK cannot enforce
it. `--allow-unpriced-gateway-spend` weakens that protection and should be used
only after the caller explicitly accepts the risk.

Provider-backed commands can authorize paid work. Discovery, `doctor`, and
static validation do not execute an application.

## Run workflows

### Finite inputs

Use `run` for normal workflow parameters and bounded files:

```bash
livepeer-roboflow run --workflow workflow.json \
  --provider endpoint \
  --input prompt='"Summarize this in one sentence."' \
  --json
```

`--input` is repeatable and uses `KEY=JSON_VALUE`, so strings need JSON quotes
inside the shell argument. Read workflow results from `result.outputs` in the
returned `livepeer.cli.v1` JSON envelope.

The new endpoint-backed Kokoro text-to-speech workflow is available as a
concrete example:

```bash
livepeer-roboflow validate \
  example-workflows/kokoro-tts-endpoint.json --json
livepeer-roboflow run \
  --workflow example-workflows/kokoro-tts-endpoint.json \
  --provider endpoint \
  --timeout-seconds 30 \
  --input text='"Hello from Livepeer."' \
  --json
```

The installed typed blocks also cover realtime and single-shot transcription,
image understanding, image generation, image upscaling, background removal,
stem separation, and text completion. Support and live capacity vary by
provider and application, so inspect `blocks`, `describe-block`, `search`, and
`doctor` before a paid call:

```bash
livepeer-roboflow search --configured-only --json
```

### Video streams

Use `stream` when Roboflow should decode and schedule a video source frame by
frame:

```bash
livepeer-roboflow stream \
  --workflow example-workflows/stock-pipeline-frame-history.json \
  --source ./video.mp4 \
  --max-fps 5 \
  --json
```

Add `--provider endpoint` or `--provider gateway_sdk` only if the workflow
contains Livepeer blocks. `stream --json` writes JSON Lines: prediction records
as callbacks arrive, followed by one terminal summary or safe error record.

### Direct capability helpers

For a single capability call without authoring a workflow:

```bash
livepeer-roboflow transcribe ./audio.wav \
  --provider endpoint --timeout-seconds 60 --json
livepeer-roboflow analyze ./image.png \
  --provider endpoint --prompt "Describe the scene" --json
```

Use workflow JSON when combining blocks, branching, gating, or repeating the
same operation.

## Workflow packs

The shipped packs are `meeting-memory`, `auto-clipper`, and
`highlight-extraction`. They run through the same finite host as ordinary
workflow JSON:

```bash
livepeer-roboflow list --json
livepeer-roboflow validate meeting-memory --json
livepeer-roboflow run meeting-memory \
  --provider endpoint \
  --input image='"/absolute/path/to/frame.png"' \
  --input video_metadata='{"source":"sample"}' \
  --json
livepeer-roboflow eject meeting-memory \
  --output workflow.json --json
```

Each directory under `workflow-packs/` documents its inputs, required
capabilities, outputs, and staged execution examples.

## Media sources

Choose the path from the source you already have:

| Source | Command path |
| --- | --- |
| Local file or direct HTTP media | `run` or `stream` |
| Direct HLS, RTSP, or RTMP video | core `stream` |
| Public YouTube VOD page | `resolve-source --materialize`, then `run` or `stream` |
| Supported public live page with synchronized A/V | optional `livepeer-roboflow-live-media` app |

Use structured source diagnostics when unsure:

```bash
livepeer-roboflow resolve-source SOURCE --preflight-only --json
```

Failures include stable `error_code` and `suggested_fix` fields. A recognized
platform URL without the optional dependency reports
`source_resolver_unavailable` and tells the caller to install
`roboflow-livepeer-blocks[platform]`.

### Direct media stays direct

Do not resolve an already usable media URL:

```bash
livepeer-roboflow stream --workflow video.workflow.json \
    --source https://media.example/live/index.m3u8 \
    --json
```

### Public YouTube VOD

Materialize a finite page with explicit size and duration bounds, then read
`result.plan.video_uri` from the JSON response and pass that local path to a
stock host:

```bash
livepeer-roboflow resolve-source \
  "https://www.youtube.com/watch?v=VIDEO_ID" \
  --materialize \
  --max-download-bytes 500000000 \
  --max-duration-seconds 600 \
  --json

livepeer-roboflow stream \
  --workflow video.workflow.json \
  --source /path/from/result/plan/video_uri \
  --json
```

### Public live media

Live platform URLs are resolved and consumed inside the optional live-media
process so signed playback URLs and private headers are not exposed. Twitch
live with one combined audio/video rendition is the supported V1 target.
YouTube live pages that expose only separate audio and video renditions fail
closed in V1.

A real persistent audio capability requires a provider, reviewed profile,
capability, and application:

```bash
livepeer-roboflow-live-media \
  https://www.twitch.tv/CHANNEL \
  video.workflow.json \
  --audio-mode stream \
  --provider gateway_sdk \
  --audio-profile PROFILE \
  --audio-capability CAPABILITY \
  --audio-application APPLICATION \
  --max-duration-seconds 300 \
  --jsonl-output events.jsonl
```

Preflight the selected application with `doctor --network-discovery` before
launch. Live capacity is not guaranteed by catalog presence.

For a caller-owned runner that implements the reviewed Moatus diarized
transcription profile, install and enable the extension, then bind its base URL
at launch:

```bash
python3 -m pip install -e extensions/moatus-workflows-plugin

WORKFLOWS_PLUGINS=moatus_workflows_plugin \
  livepeer-roboflow-live-media \
  https://www.twitch.tv/CHANNEL \
  video.workflow.json \
  --audio-mode stream \
  --provider endpoint \
  --audio-capability audio.diarized_transcription.stream \
  --audio-profile livepeer.audio-diarized-transcription.websocket@v1 \
  --audio-application nemo-diarized-asr \
  --audio-endpoint-url https://RUNNER_HOST \
  --max-duration-seconds 300 \
  --jsonl-output events.jsonl
```

The endpoint launcher adds neither authentication nor TLS. Use HTTPS or a
trusted private network and keep the URL outside workflow JSON. JSONL events
are flushed as they arrive, making the output readable before an unbounded
source ends.

## Local synchronized-media check

The optional live-media app coordinates one source: video goes to stock
`InferencePipeline`, while audio uses either bounded `ExecutionEngine` windows
or an explicit persistent capability session. It is not a third workflow
host.

Validate the credential-free fixture without opening a provider:

```bash
livepeer-roboflow-live-media \
  synthetic-av://aligned \
  video.workflow.json \
  --audio-workflow audio.workflow.json \
  --fake-capability-client \
  --validate-only
```

`--audio-mode windowed` is the default and requires `--audio-workflow`.
Persistent audio is explicit with `--audio-mode stream`, `--audio-profile`,
and `--audio-capability`. `--fake-capability-client` and
`--offline-fixture-host` are test helpers, not production providers.

## Security and workflow boundaries

- Workflow JSON contains workflow decisions only.
- Credentials come from environment configuration and are recursively
  redacted from structured CLI output.
- Provider choice, spend limits, account routing, and persistent sessions are
  launch configuration.
- Platform cookies, private/authenticated media, DRM bypass, and arbitrary
  extractor arguments are not supported.
- Resolved signed URLs, private request headers, and backend extraction data
  stay inside the source process.
- Live or paid calls are explicit operations and are never part of ordinary
  tests.

## Repository map

- `roboflow_livepeer_blocks/`: installed Livepeer workflow blocks.
- `livepeer_roboflow/`: CLI, finite/stream hosts, runtime, capabilities, and
  source adapters.
- `livepeer_roboflow_live_media/`: optional synchronized-media coordinator.
- `example-workflows/`: portable workflow examples.
- `workflow-packs/`: shipped reusable packs.
- `capability-manifests/`: reviewed application interface profiles.
- `skills/livepeer-workflow-construction/`: agent-facing authoring and recovery
  guidance, mirrored by the `livepeer-agent-media` plugin.

The normative specifications live under `docs/specifications/`, with decisions
under `decisions/`. `AGENTS.md` is the repository rulebook. Files under
`references/` are vendored compatibility references and must not be edited.

## Development checks

```bash
python3 -m compileall -q \
  livepeer_roboflow roboflow_livepeer_blocks livepeer_roboflow_live_media
python3 -m pytest -q tests
python3 -m livepeer_roboflow validate workflow.json --json
```
