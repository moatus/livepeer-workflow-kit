# meeting-memory run examples

The three product levels all use the same source-agnostic `WorkflowImage` pack and
return:

```text
input + workflow + session = events + artifacts + search
```

`meeting-memory` is the workflow-pack and live-session technical demo;
Auto-Clipper is the roadmap's Phase 4 flagship.

Runners are remote. These commands do not start transcription or vision model
containers.

For a finite file, explicit `--provider runner` selects Decision 012's
`bounded_http_at_eof` audio mode. The runtime reads its existing PCM fanout once
through EOF and then makes one real bounded local CPU ASR call. It does not use
or download GPU-oriented streaming models.

## Level 1 — run

Use a readable media file for the simplest deterministic path:

```bash
livepeer-roboflow run meeting-memory \
  --source ./samples/meeting.mp4 \
  --duration 60
```

The source is resolved through the first-class `resolve_source` runtime API. Video
frames enter the stock installed Roboflow `InferencePipeline`; audio is demuxed once
into the runtime PCM reader. The returned JSON identifies the session, `events.jsonl`,
artifact manifest, search handle, and terminal status.

With already-running audio and vision runner bindings, the non-paid T1 variant
is:

```bash
livepeer-roboflow doctor meeting-memory \
  --source ./samples/meeting.mp4 \
  --provider runner --json

livepeer-roboflow run-session meeting-memory \
  --source ./samples/meeting.mp4 \
  --duration 60 \
  --provider runner \
  --max-cost-usd 0 \
  --json
```

This path is finite-source only, genuine and `recorded=false`, but
`testing_tier=T1` and `t2_eligible=false`. It performs no payment/settlement,
never falls back, and cannot satisfy a phase gate. The known fake streaming
transcript sentinel, generic placeholder text, unsuccessful response,
missing/synthetic ASR identity, or absent/invalid explicit segment and word
timestamps fails the run. Cancellation terminates and reaps the bounded HTTP
worker even if client close does not unblock it. A live/HLS/RTSP/RTMP/listener
source under `runner` is rejected before its audio tap opens; use a real
streaming production provider for those sources. Explicit `endpoint` audio
without its production API key also fails closed and never uses the direct
runner WebSocket. A zero cost ceiling is runner-only; `endpoint` and
`gateway_sdk` reject `--max-cost-usd 0`.

An HTTP 2xx does not override the JSON body: all top-level and nested lifecycle
statuses are considered, only `success`/`completed` pass, and nested
`failed`/`error` cannot be masked by top-level success. Any standalone or
compact `fake`, `mock`, `placeholder`, or `synthetic` marker in transcript or
segment text fails. This may reject genuine speech containing those strings;
the finite T1 runner path deliberately prefers that false positive over fake
proof.

## Level 2 — choose an adapter

The source registry accepts direct and listener-backed URIs without changing the
workflow:

```bash
# HTTP/HLS
livepeer-roboflow run meeting-memory \
  --source https://media.example/meeting.m3u8 \
  --duration 30

# Existing RTSP or RTMP listener
livepeer-roboflow run meeting-memory \
  --source rtsp://127.0.0.1:8554/meeting \
  --duration 60

# Screen adapter
livepeer-roboflow run meeting-memory \
  --source 'screen://desktop?display=:0' \
  --duration 30
```

For OBS/browser ingest, configure a real local listener such as MediaMTX, preflight it,
then publish to the normalized endpoint:

```bash
livepeer-roboflow resolve-source mediamtx://meeting \
  --mediamtx-binary /usr/local/bin/mediamtx \
  --json
```

There is no `auto` source or signaling-server input in this pack.

## Level 3 — eject and edit

```bash
livepeer-roboflow eject meeting-memory --output workflow.json
```

The exported JSON is an ordinary `WorkflowImage` graph. Add or replace image-processing
steps as normal Roboflow blocks; keep transport/source and PCM audio handling in the
session runtime.

## Validate, doctor, then run

```bash
livepeer-roboflow validate meeting-memory
livepeer-roboflow doctor meeting-memory --source ./samples/meeting.mp4
livepeer-roboflow run meeting-memory \
  --source ./samples/meeting.mp4 \
  --duration 60
```

`validate` is static. `doctor` performs source-adapter and remote-capability preflight
and returns actionable JSON for an unreachable input, missing MediaMTX binary, dead
runner, unwritable sink, or invalid budget.

For the finite runner path, `doctor` checks the real bounded audio endpoint
rather than accepting the fake WebSocket engine. The combined AV lifecycle
waits for the finite PCM branch and its one bounded response even if video
finishes first; cancellation still stops both workers and releases the single
upstream source.

For authoritative vanilla/full validation, install the supported `inference`
distribution and run outside every Roboflow checkout with no
`references/roboflow-inference` entry on `PYTHONPATH`. That reference tree is
read-only, compatibility-only material. No Roboflow fork or reference checkout
is edited for this proof; editing or importing one does not count as the stock
path.
