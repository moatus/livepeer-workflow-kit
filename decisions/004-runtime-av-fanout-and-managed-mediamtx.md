# Decision 004 — Runtime AV Fanout and Managed MediaMTX

## Context

Roboflow's stock `InferencePipeline.init_with_workflow()` owns its video capture
and injects decoded frames into a workflow `image` input. It does not expose the
source audio track. Opening the same live RTSP, RTMP, HTTP, or HLS source again
for transcription would violate the roadmap's requirement that the session
runtime connect to the external source once, and Roboflow's timestamps alone do
not prove audio/video synchronization.

Tier-3 `obs://` and `browser://` sources also require a real listener. Returning
predicted RTMP, HLS, or WHIP URLs without starting or leasing that listener is
not a successful adapter lifecycle.

## Options

1. Open the live source independently in `InferencePipeline` and in an audio
   demuxer.
2. Fork or replace Roboflow's pipeline so it exposes audio.
3. Keep the stock pipeline and insert a session-owned, single-input local
   fanout; use a managed MediaMTX process for Tier-3 protocol listeners.

## Choice

Choose option 3.

- Tier-1 resolution remains direct and process-free.
- For an AV session over a live network source, the session runtime starts one
  ffmpeg input. It publishes a local video branch for the unmodified stock
  `InferencePipeline` and exposes a PCM16 branch to the runtime transcription
  worker. The runtime starts draining audio before video execution, supervises
  both branches, and stops their process group on every terminal path.
- Media time is derived from the shared input PTS/sample clock. A gate must use
  known audio/video markers, assert a single external upstream start, and
  measure drift; copying a timebase descriptor is insufficient.
- `obs://` and `browser://` prefer a runtime-managed MediaMTX binary with
  generated loopback-safe configuration, readiness checks, path isolation,
  ownership, and deterministic shutdown. An already-running compatible
  MediaMTX may be leased. Missing binaries produce an actionable preflight
  failure.
- Legacy custom listener aliases may remain for compatibility diagnostics, but
  a predicted endpoint does not count as a started Tier-3 listener or gate
  evidence.
- The MediaMTX binary is not committed to the Python wheel and is never silently
  downloaded by a gate. Installation and checksum verification remain explicit.

This preserves the vanilla-Roboflow boundary: the workflow JSON is an
image-input graph and the stock pipeline consumes only a local video URI.
Audio remains in the justified session-runtime path until Roboflow gains an
upstream audio kind.

## Consequences and verification

- The stock and session-runtime tests must use byte-identical workflow JSON.
- Cancellation must terminate and join the pipeline, audio worker, publisher,
  and owned listener without orphan processes or blocked pipes.
- Phase 2 requires an actual local MediaMTX + ffmpeg RTMP E2E and an AV marker
  test; mocks only cover the unit contract.
- A future upstream Roboflow audio-kind integration may remove the local fanout,
  but only after it preserves the same event, artifact, timebase, and lifecycle
  contracts.

## Governing text amended

- `../proposal/livepeer-agent-media-roadmap.md`, Phase 2 ingestion model and
  exit criteria.
- `../proposal/livepeer-agent-media-product-spec.md`, Roboflow block,
  authoring, and workflow-runtime contracts.

## Upstream references

- [MediaMTX installation](https://mediamtx.org/docs/kickoff/install)
- [MediaMTX Control API](https://mediamtx.org/docs/features/control-api)
- [MediaMTX configuration](https://mediamtx.org/docs/features/configuration)
- [MediaMTX architecture](https://mediamtx.org/docs/features/architecture)
- [MediaMTX MIT license](https://mediamtx.org/docs/misc/license)
