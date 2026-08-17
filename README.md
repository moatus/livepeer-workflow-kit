# Livepeer Agent Media (Workflow Kit)

This repository is the canonical Livepeer Agent Media product repo. It provides a
standard Roboflow Workflows plugin, the `livepeer-roboflow` session CLI, workflow
packs, capability binding, durable events/artifacts/search, and an agent skill.

It lets an agent build and run workflows that capture media, transcribe audio, analyze visuals, extract text, and produce durable artifacts such as transcripts, frame summaries, event logs, and highlight clips.

The kit is designed to be self-owned: it can run from your machine, while GPU-heavy work such as transcription and vision analysis can be offloaded to Livepeer Modules through Cloudspe. Self-hosted runners are still possible, but remote Livepeer services are the default path.

## Current M5 Gateway canary

The supported public Gateway executor is intentionally narrow: one bounded
`livepeer_text_completion@v1` block, not arbitrary Roboflow composition. The
supported clean host prerequisite is Python 3.12 with `pip`; no `venv`,
`ensurepip`, or `python3.12-venv` package is required. The user-scoped install
below works verbatim on the supported host and installs stock Roboflow
Inference, the official Gateway SDK, and dotenv as normal dependencies. On
PEP 668 distributions, `--break-system-packages` permits the explicitly
user-scoped install; it does not write system package directories.

<!-- decision020-clean-install-start -->
```bash
python3.12 -m pip --version
python3.12 -m pip install --user --break-system-packages --no-warn-script-location ./roboflow_livepeer_blocks-0.1.0-py3-none-any.whl
python3.12 -m pip check
cp "$(python3.12 -c 'import site; print(site.USER_BASE)')/share/livepeer-agent-media/.env.example" .env
python3.12 -m livepeer_roboflow build text-completion-single-block --output workflow.json --json > build-result.json
python3.12 -m livepeer_roboflow validate workflow.json \
  --input prompt='"Reply with OK."' \
  --input provider='"runner"' \
  --provider runner --max-cost-usd 0 --json > validate-result.json
python3.12 -m livepeer_roboflow run --workflow workflow.json \
  --input prompt='"Reply with OK."' \
  --input provider='"runner"' \
  --provider runner --max-cost-usd 0 --recorded-local \
  --json > recorded-result.json
```
<!-- decision020-clean-install-end -->

Put the official `LIVEPEER_GATEWAY_TOKEN` in `.env`. The console and module
entrypoints search from the current project and load `.env` without overriding
explicit environment values. Then run the one current production command:

```bash
python3.12 -m livepeer_roboflow run --workflow workflow.json \
  --input prompt='"Reply with OK."' \
  --input provider='"gateway_sdk"' \
  --provider gateway_sdk --max-price-wei 1000000000000000 \
  --timeout-seconds 5 --json
```

The required native value is the exact command-wide authorization budget. One
integer ledger spans every SDK metered tick and candidate, rejecting only a
tick that would exceed the remaining budget before signer I/O. SDK discovery
order, payment challenges, refresh, and metered funding retain SDK behavior.
Every outcome reports native authorization/payment state and leaves USD actual
unknown unless an authenticated PymtHouse usage result supplies it.

## Product and Phase 5 Boundary

- `livepeer-workflow-kit` is the canonical product repository.
- Phase 2 video uses the stock installed Roboflow `InferencePipeline` to run
  portable, source-agnostic `WorkflowImage` graphs. Audio stays outside the
  Roboflow graph in the supervised session runtime.
- `resolve_source` is a first-class runtime API and CLI surface. Direct,
  sidecar, and listener-backed adapters normalize inputs without adding source
  blocks to workflow JSON.
- No Roboflow fork or reference checkout is edited or counts as vanilla proof.
  `references/roboflow-inference` on `PYTHONPATH` is compatibility-only, not
  the authoritative installed-stock/full validation path.
- `meeting-memory` is a workflow pack and the live-session technical demo.
  **Auto-Clipper is the Phase 4 flagship** in the governing roadmap.
- Phase 3 is the skill-first MVP. The installable
  `livepeer-agent-media` plugin bundles the agent skill and the
  `livepeer-roboflow` CLI; finite commands emit stable `livepeer.cli.v1` JSON.
- No MCP server is required or shipped. MCP is deferred until a shell-less
  hosted agent or partner integration triggers it.
- Phase 4 ships the separate `livepeer-auto-clipper` skill and
  `auto-clipper` pack. A typed runtime recipe keeps whole-recording operations
  outside the portable Roboflow graph: it materializes a finite source once,
  requires model-returned word timestamps, ranks moments through a bounded
  dynamically discovered Qwen route, and renders checksummed 9:16 clips,
   captions, and publishing manifests locally. Publishing still requires
   explicit approval.
- Phase 5 makes the Foundation discovery-service catalog the preferred
  `capabilities`/`search` source when configured. The CLI validates the
  Foundation response and reports an explicit LOC/local fallback when it is
  unavailable; catalog fallback does not change the selected execution
  provider.
- Phase 5 also adds a portable Storyboard content-generation block and the
  source-agnostic `storyboard-approved-recipe` golden. Execution is
  approval- and cost-gated. No external publishing has been performed.
- No Phase 5 MCP trigger was found. The skill plus stable JSON CLI remains the
  agent API, and MCP stays deferred.
- Gateway SDK Primary M5 exposes exactly one provider-neutral
  `livepeer_text_completion@v1` block and the
  `text-completion-single-block` golden. `run --workflow` accepts only declared
  typed JSON inputs and an explicit provider; it
  validates against installed stock Roboflow before provider construction and
  persists secret-free finite-run hashes/events/artifacts/search. Static SDK
  compatibility is catalog metadata, not an execution prerequisite. The explicit public `--recorded-local --provider runner
  --max-cost-usd 0` path executes the shipped deterministic fixture and is
  recorded/non-paid/T2-ineligible. General arbitrary Roboflow composition is a
  later roadmap decision.
- Auto-Clipper's first live T2 attempt timed out after 900 seconds in the
  canonical paid vision data plane after one source materialization and one
  sampled frame. It produced no artifacts, charge/settlement remain unknown,
  and the separate historical failed record does not satisfy the gate. The
  inherited `gateway_sdk` signer-credential blocker is also still open.

## Give This To Your Agent

The product artifact is the installable plugin, not a source checkout. In a
development checkout, the same bundled skill can be invoked directly:

```text
Use the skill in skills/livepeer-workflow-construction to set up and run my media workflow.
```

The skill acts like a step-by-step setup wizard. It asks only for information the agent cannot infer or do itself, then builds and runs the workflow.

The wizard walks the agent and user through:

1. **Ingest Settings #1 - Capture source**
   - A file, camera, or existing HTTP/HLS/RTSP/RTMP source
   - Browser tab with the VDO.Ninja Video Capture extension
   - OBS as a custom RTMP stream

2. **Ingest Settings #2 - Source setup**
   - The agent calls `resolve_source` and preflights the selected adapter.
   - Direct sources need no container. Browser/OBS publishing may use an
     existing or runtime-managed listener; Docker is optional packaging.

3. **Processing Backend**
   - Livepeer Modules through Cloudspe
   - Self-hosted model containers

4. **Processing Setup**
   - For Cloudspe, the user provides a Livepeer/Cloudspe API key.
   - For self-hosting, the user provides/deploys the model runner containers.

5. **Workflow Goal**
   - For example: capture one minute, transcribe audio, analyze slides, summarize, or cut a highlight clip.

After the wizard has the missing pieces, the agent uses the repo's workflow builder,
source resolver, session runtime, and Livepeer blocks to create and run the workflow.

## Example: Meeting Copilot

A meeting copilot built with this kit can run from your machine, watch a browser tab or call, and use Livepeer services for the expensive media intelligence work.

```text
browser tab or call
  -> Chrome capture extension
  -> optional local listener + source adapter
  -> supervised workflow session
       -> stock Roboflow InferencePipeline (video)
       -> runtime PCM path (audio)
  -> Livepeer transcription + vision modules
  -> local artifacts, summaries, and clips
```

The full stack can:

- capture a browser tab, webinar, call, demo, or screenshare through the Chrome extension
- resolve file, URL, device, browser/VDO, or OBS/RTMP sources through the runtime adapter registry
- resolve and preflight active streams before capture
- record bounded windows of audio and video
- transcribe speech with Livepeer audio transcription modules
- analyze screen frames with Livepeer vision modules
- extract visible text from slides, docs, IDEs, dashboards, and shared screens
- detect slide/frame changes and preserve sampled frames
- write structured events, transcripts, visual results, and status files
- summarize what happened using the transcript and visual artifacts
- cut short highlight clips from the captured media
- keep all workflow artifacts on your machine while offloading GPU-heavy inference

For browser tab capture, use this Chrome extension with the kit:

```text
https://chromewebstore.google.com/detail/vdoninja-video-capture/hppndmepdhaplfamkeblnhpjmiigcdij
```

The extension publishes the browser tab to the local bridge. The workflow then consumes that bridge stream. Because the local bridge uses a self-signed HTTPS/WSS certificate, open and accept the local status URL once before starting browser capture:

```text
https://localhost:9443/statusz
```

## What Is Included

- `roboflow_livepeer_blocks/`: Livepeer transcription, visual-analysis,
  provider, and workflow-authoring blocks, plus legacy compatibility aliases.
- `livepeer_roboflow/`: pack loader, capability broker, schemas, supervised session runtime, templates, and CLI.
- `workflow-packs/meeting-memory/`: the canonical bounded meeting-memory pack.
- `workflow-packs/auto-clipper/`: the Phase 4 recording-to-captioned-shorts flagship pack.
- `example-workflows/`: portable golden workflows for supported patterns.
- `example-workflows/storyboard-approved-recipe.json`: the Phase 5 portable,
  execution-approval-gated Storyboard golden.
- `example-workflows/text-completion-single-block.json`: the M4 portable,
  provider-parameterized bounded text-completion golden.
- `plugins/livepeer-agent-media/`: the Phase 3 skill + CLI plugin scaffold;
  the release bundle embeds the built wheel.
- `runners.toml`: task-to-runner capability bindings consumed by the runtime.
- `gates/phase-1/`: executable JSON Phase 1 gate and secret-free T2 evidence.
- `gates/phase-4/`: cumulative Auto-Clipper T2 and blind T3 gate.
- `gates/phase-5/`: cumulative Foundation discovery, Storyboard,
  release-preparation, MCP-deferral, authoritative live T2, and inherited-gate
  validation. Phase 5 stays red until deployed Foundation and bounded real
  Storyboard evidence is present.
- `release/phase-5/`: approval-ready publication and ecosystem drafts. These
  files are preparation artifacts; nothing has been published externally.
- `scripts/run_workflow_session.py`: generic persisted workflow session runner.
- `scripts/run_livepeer_ingest.py`: optional listener packaging for VDO/WebRTC
  on 9443 plus RTMP on 1935.
- `scripts/run_vdo_signaling_bridge.py`: VDO/WebRTC signaling bridge for browser-extension publishing.
- `skills/livepeer-workflow-construction/`: agent-facing workflow construction skill.
- `skills/livepeer-auto-clipper/`: one-prompt flagship skill for finite recordings.
- Docker workbench for repeatable execution.

## Optional Local Listener Packaging

Direct sources do not require a container. For browser-extension and OBS
publishing, one optional local listener package can expose both protocols:

```bash
docker compose up -d livepeer-ingest
```

It exposes:

- VDO/WebRTC signaling for the browser extension on `wss://localhost:9443`
- RTMP ingest/playback for OBS on `rtmp://localhost:1935/live/<stream-key>`

The ingest service stores its local TLS certificates in a dedicated runtime volume, not under `artifacts/`. The `artifacts/` directory is reserved for workflow outputs.

Container-side workflow URLs are:

```text
wss://livepeer-ingest:9443
rtmp://livepeer-ingest:1935/live/livepeer
```

The compose network also preserves `wss://vdo-signaling-bridge:9443` as an alias for existing VDO workflows.

## Browser Capture

For browser/webinar capture, run the bridge and publish from the Chrome extension to:

```text
wss://localhost:9443
```

Before starting the extension stream in Chrome, open the HTTPS status URL once and accept the local self-signed certificate:

```text
https://localhost:9443/statusz
```

Host status check:

```bash
curl -sk https://localhost:9443/statusz
```

An active publisher should show `stream_count > 0`.

Inside Docker, use the compose service URL:

```text
wss://livepeer-ingest:9443
```

## OBS RTMP Capture

In OBS, use Settings -> Stream:

```text
Service: Custom
Server: rtmp://localhost:1935/live
Stream Key: livepeer
```

Keep the workflow JSON unchanged and pass the published RTMP URL to the
session runtime:

```bash
livepeer-roboflow run meeting-memory \
  --source rtmp://livepeer-ingest:1935/live/livepeer \
  --duration 60
```

`resolve_source` preflights the source, the stock installed
`InferencePipeline` consumes the normalized video branch, and the runtime owns
the PCM16 audio branch. Transport settings never enter the portable graph.

## Docker Path

```bash
docker compose up -d livepeer-ingest

docker compose run --rm \
  -v /absolute/host/run-dir:/workspace/authoring-test \
  -e LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY \
  -e LIVEPEER_OPEN_CLEARINGHOUSE_URL \
  livepeer-poc run-session /workspace/authoring-test/workflow.json \
  --run-id run-001 \
  --source-preflight wss://livepeer-ingest:9443 \
  --runtime-param source=auto
```

## Native Path

Native install is supported when the host has Python, ffmpeg, GStreamer, PyGObject, and the required GStreamer plugins installed.

```bash
python3 -m pip install -e .
python3 -m pip install -r docker/requirements.workbench.txt
export LIVEPEER_OPEN_CLEARINGHOUSE_URL=https://loc.cloudspe.com
export LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY=...
```

For legacy compatibility diagnostics only, a developer may add
`references/roboflow-inference` to `PYTHONPATH`. Clear it for stock
`InferencePipeline` validation; checkout-backed imports do not count as the
vanilla/full proof.

Run the bridge natively:

```bash
python3 scripts/run_vdo_signaling_bridge.py --host 0.0.0.0 --port 9443
```

Run a workflow session natively:

```bash
python3 scripts/run_workflow_session.py workflow.json \
  --run-id run-001 \
  --source-preflight wss://localhost:9443 \
  --runtime-param source=auto
```

Use `wss://localhost:9443` in workflow source settings for native execution.

## Provider Default

Livepeer Modules via Cloudspe is the default remote provider. Set:

```bash
LIVEPEER_OPEN_CLEARINGHOUSE_URL=https://loc.cloudspe.com
LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY=...
```

Self-hosted audio or vision runners are an explicit alternative mode, not the default.

For a directly deployed Florence-compatible vision container, set:

```bash
FLORENCE2_RUNNER_URL=http://127.0.0.1:8081
LIVEPEER_VISION_BACKEND=remote
```

Then select the development provider explicitly:

```bash
livepeer-roboflow analyze ./frame.png \
  --provider runner --max-total-units 1 --offline --json
```

The command resolves the already-running service through `runners.toml`; it
does not start Docker or contact provider discovery. Containers on the kit
Compose network use `http://florence2-runner:8080`. Results are labeled
self-hosted, non-paid, T1-only, and T2-ineligible. They do not satisfy gates
requiring paid vision selection and settlement through the Livepeer data plane.

For finite-source meeting-memory only, Decision 012 also uses an
already-running audio binding in `bounded_http_at_eof` mode: consume the
existing PCM tap once, then make one genuine non-recorded bounded CPU
transcription call. It never accepts the fake streaming sentinel, never falls
back, and never earns T2 credit. It also requires a successful response,
genuine ASR identity, and explicit finite segment/word timing; durable events
retain that identity and canonical shared-timebase timing without duplicated
normalization. Its bounded HTTP child is reaped on cancellation even when
client close cannot interrupt the synchronous call. Live sources still require
real streaming, and production `endpoint` audio never falls back to a runner
when its API key is absent.
The truthful zero-payment invocation may use `--max-cost-usd 0` only with
`provider=runner`. Production providers reject zero as a usage error.

## Validation

```bash
python3 -m compileall -q livepeer_roboflow roboflow_livepeer_blocks scripts tests
python3 -m pytest -q tests workflow-packs
python3 -m livepeer_roboflow validate meeting-memory --json
bash -n docker/entrypoint.sh
docker compose config --quiet
python3 gates/phase-1/run.py --json
python3 gates/phase-2/run.py --json
python3 gates/phase-3/run.py --json
python3 gates/phase-4/run.py --json
python3 gates/phase-5/run.py --json
```

The Phase 1 gate is deliberately stricter than local tests. Its historical
meeting-memory summary lacks the workflow, live doctor/validate, source,
session, artifact, payment, and budget provenance now required by the gate, so
a fresh bounded T2 capture is required. The current LOC catalog exposes no
compatible image-understanding offering, so the supplementary one-image paid
proof is externally blocked and no paid vision call was attempted. A separate
one-second, one-unit Whisper smoke proves only the endpoint and exact
settlement path. When a compatible vision offering appears, its proof must
also confirm that the roadmap-required account hard spend cap is configured.

The cumulative Phase 2 gate separately checks that the exact canonical
meeting-memory graph runs unmodified through an installed stock
`InferencePipeline` outside any Roboflow checkout and through the supervised
session runtime. A reference-checkout `PYTHONPATH` run is compatibility
evidence only and cannot satisfy that boundary. Phase 2 also remains open on
real-network Tier-2 and Tier-3 ingest sessions and the credential-gated live
`gateway_sdk` parity call; local adapter evidence does not satisfy those T2
rows.

Runner outage diagnosis and the GPU-host escalation packet are documented in
[`docs/operations/remote-runner-outages.md`](docs/operations/remote-runner-outages.md).

The cumulative Phase 3 gate adds the stable CLI contract, portable golden
workflows, the single installable plugin bundle, every-verb live T2 evidence,
and a repo-less blind T3 evaluator. It remains red while the Phase 2
`gateway_sdk` live parity sub-gate awaits human-provisioned signer credentials.

The cumulative Phase 4 gate adds Auto-Clipper's real-network recording-URL
loop and a fresh repo-less evaluator using only the packaged plugin and
`livepeer-auto-clipper` skill. It verifies model word timestamps, bounded Qwen
ranking, one-time source materialization, retrievable 9:16 captioned clips,
checksums, and an approval-gated publishing handoff. It inherits the same
signer sub-gate until credentials are provisioned. Its first canonical paid
vision attempt timed out after 900 seconds before artifacts; T2 therefore
remains open, with unknown charge/settlement, until the vision data plane is
reviewed and a later authorized run passes.

The cumulative Phase 5 gate adds the Foundation discovery-service catalog
contract, Foundation-first CLI discovery with explicit LOC/local fallback, the
portable Storyboard block/golden, and release-preparation artifacts. It found
no MCP trigger and performed no external publishing. It inherits both the
Auto-Clipper vision data-plane blocker and the live `gateway_sdk`
signer-credential blocker. It also remains red until authoritative deployed
Foundation and bounded real Storyboard T2 evidence exists. No Roboflow checkout
is edited or accepted as vanilla proof.
