# meeting-memory

`meeting-memory` turns a bounded audio/video source into durable events, artifacts, and
search:

```text
input + workflow + session = events + artifacts + search
```

This is a workflow pack and the product's live-session technical demo. It is
not the roadmap flagship: **Auto-Clipper is the Phase 4 flagship**.

The pack uses a portable, ordinary Roboflow `WorkflowImage` graph. The session runtime
resolves `source` through the ingest adapter registry and passes the video branch to
stock Roboflow `InferencePipeline.init_with_workflow(video_reference=...)`. Audio stays
outside the graph because Roboflow has no audio workflow kind: the runtime owns one
ffmpeg demux/fanout, reads its PCM pipe, and sends frames to
`audio.transcribe.stream`. Both branches share one media-relative timebase.

Model runners are remote capabilities consumed by URL. Running the pack never starts a
model container.

Decision 012 adds one explicit development-only exception for a finite source:
with `--provider runner`, the runtime selects `bounded_http_at_eof`, consumes
that same PCM tap once through EOF, writes one WAV on the shared timebase, and
calls the already-running runner's bounded `POST /v1/audio/transcriptions`
endpoint exactly once. This is genuine, non-recorded local CPU ASR, not the
runner's fake WebSocket smoke engine. It is labeled self-hosted, non-paid,
zero-cost, T1, and T2-ineligible; it never falls back or satisfies a phase
gate. Acceptance requires success, a genuine ASR model identity, and explicit
finite in-range segment and word timestamps; no whole-file timing is
synthesized. Live/non-finite sources still require a real streaming `endpoint`
or `gateway_sdk` provider.

## Pack contents

| File | Purpose |
| --- | --- |
| `pack.yaml` | Inputs, capability requirements, budget, artifact, search, and test contract. |
| `workflow.json` | Source-agnostic Roboflow `WorkflowImage` graph. |
| `examples/run.md` | Run, customize, eject, validate, and diagnose examples. |
| `tests/fixtures/meeting-60s/` | Schema-valid golden session outputs. |

The workflow is intentionally small:

```text
$inputs.image
  -> livepeer_image_screen_understanding
       -> visual_result + visual_events + visual_artifacts + usage + status
```

`video_metadata` is passed through. There are no in-graph VDO, RTMP, capture, or audio
source blocks.

## Runtime source contract

`source` is required and is not given a magic `auto` default. Built-in adapter families
include:

- Tier 1, process-free: file, camera device, HTTP, HLS, RTSP, and RTMP pull.
- Tier 2, managed sidecar: screen, microphone, restricted command templates, and
  runtime-owned ffmpeg fanout.
- Tier 3, listener-backed: OBS/browser publishing and explicit MediaMTX.

`resolve_source` is the first-class runtime API; its CLI spelling is
`resolve-source`.

Every selected adapter normalizes to `video_uri`, optional `audio_tap`, and `timebase`.
For an A/V run, the runtime first resolves the requested source and then opens that
concrete URI once through ffmpeg, producing a local video endpoint for Roboflow and
PCM16 audio for transcription. Adapter processes are argument-vector only, bounded by
the session lifecycle, and cleaned up on completion, failure, or cancellation.

Examples:

```bash
livepeer-roboflow run meeting-memory \
  --source ./samples/meeting.mp4 \
  --duration 60

livepeer-roboflow run meeting-memory \
  --source https://media.example/meeting.m3u8 \
  --duration 30

livepeer-roboflow run meeting-memory \
  --source rtmp://127.0.0.1:1935/live/meeting \
  --duration 60
```

OBS/browser publishing uses a real local listener. Select `mediamtx://meeting` or pass
an explicit MediaMTX binary to the source-resolution/doctor surface; the runtime never
downloads one implicitly.

## Capabilities and outputs

Required capabilities:

- `audio.transcribe.stream` (`^1.0`, WebSocket)
- `vision.screen_understanding` (`^1.0`, HTTP)

The audio binding also advertises the adjacent bounded HTTP path used only by
Decision 012's finite-source `runner` mode. A normal streaming probe fails
closed when the runner reports `engine=fake`; bounded EOF diagnosis instead
requires the canonical bounded endpoint. Bounded results are rejected if they
report failure, contain placeholder text or any synthetic model identity,
omit work units/model identity/explicit segment or word rows, or return
missing, nonnumeric, non-finite, or out-of-range timing. Accepted events retain
the genuine model identity and canonical shared-timebase media timestamps.
Mirrored `events`/`transcript_events` rows are normalized once.
The client aggregates top-level and nested lifecycle status from a 2xx verbose
response; only `success`/`completed` pass, and nested failure cannot be masked
by top-level success. Any standalone or compact `fake`, `mock`, `placeholder`,
or `synthetic` marker in transcript/segment text fails. This intentionally
permits false positives for genuine speech containing those strings because a
fake T1 proof is worse than rejecting that local development run.

The runtime writes:

```text
status.json
events.jsonl
artifact-manifest.json
workflow-result.json
search-index/
runtime-audio/transcript-events.jsonl
runtime-audio/transcript.txt
runtime-audio/transcript-result.json
```

The two transcript paths declared in `pack.yaml` are required artifacts and fail the
session if absent. Visual context is emitted by the image block as events and
capability-returned artifact descriptors; it is not represented as a nonexistent
legacy slide-manifest path.

## Validate and diagnose

```bash
# Static, no network.
livepeer-roboflow validate meeting-memory

# Adapter and remote-capability preflight.
livepeer-roboflow doctor meeting-memory --source ./samples/meeting.mp4

# Explicit finite-source T1 runner diagnosis; no paid call.
livepeer-roboflow doctor meeting-memory \
  --source ./samples/meeting.mp4 \
  --provider runner

# Resolve and lifecycle-check only the source.
livepeer-roboflow resolve-source ./samples/meeting.mp4 --json

# Export ordinary editable Roboflow JSON.
livepeer-roboflow eject meeting-memory --output workflow.json
```

The optional stock Roboflow dependency is bounded to `inference>=1.3,<2`. Version 1.3.5
and the kit's Python floor yield a Python 3.11–3.12 overlap; use Python 3.12
for the stock-pipeline validation path.
Authoritative vanilla proof installs that distribution and runs outside every
Roboflow checkout, with no reference checkout on `PYTHONPATH`. No Roboflow fork
or reference checkout is edited for this proof. The
`references/roboflow-inference` tree is read-only and compatibility-only;
editing or importing it never counts as the installed-stock/full proof.

For a finite T1 runner session, both the bounded audio and one-frame vision
bindings must already be running and configured in `runners.toml` or their URL
overrides. Use `run-session ... --provider runner --max-cost-usd 0`; zero is
accepted only for `runner` and rejected for production providers. Video
completion waits for PCM EOF and the bounded response before source cleanup;
budget/user cancellation still cancels video, audio, and the source.
