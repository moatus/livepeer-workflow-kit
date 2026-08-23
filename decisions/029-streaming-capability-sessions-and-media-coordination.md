# Decision 029 — Streaming Capability Sessions and Media Coordination

Date: 2026-08-23

## Status

Accepted.

## Context

Decision 026 introduced profile-selected Gateway connection families, but the
implemented adapters still turn every connection into one bounded,
JSON-serializable result. That is correct for ordinary Workflow block
execution and insufficient for a capability such as cache-aware streaming ASR,
where one paid runner reservation and one model state must remain alive while
an application incrementally sends media and receives events.

Decision 028 added stock Roboflow `InferencePipeline` as the long-lived video
host and intentionally excluded audio demux and A/V coordination. Stock
`InferencePipeline` still injects video frames only. Treating audio packets as
independent Workflow executions would lose streaming ASR and diarization state;
putting an audio socket or media coordinator inside a per-frame Roboflow block
would give it the wrong lifecycle and concurrency semantics.

The existing source-adapter registry, Gateway connection vocabulary, stock
`ExecutionEngine` host, and stock `InferencePipeline` host are sufficient seams
for a smaller design. What is missing is a transport-neutral persistent
capability-session primitive and an explicitly optional application that
coordinates synchronized media above the core.

## Decision

Adopt both specifications:

- `docs/specifications/004-streaming-capability-sessions.md`;
- `docs/specifications/005-synchronized-media-ingress.md`.

The product boundary is amended as follows.

1. The core Gateway transport may open a profile-selected, paid streaming
   capability session using public SDK lifecycle primitives. The runtime owns
   discovery, reservation, payment authorization, cancellation, and exact-once
   cleanup. The capability driver owns the application's framing, controls,
   and event normalization. WebSocket, trickle, and live-media connections are
   transport implementations, not capability identities.
2. A persistent capability session is not a Roboflow workflow host and is not
   exposed as a mutable SDK object to a block. Ordinary blocks still execute to
   finite Roboflow outputs. Optional applications may consume the persistent
   session API directly through an installed capability driver.
3. The existing ingest package may define reusable source-adapter,
   synchronized-media, and stock-video-binding seams. It does not become a
   workflow engine, coordinator, daemon, or default execution path.
4. Live A/V coordination, audio-mode policy, timeline joining, transcript
   accumulation, and meeting behavior live in an optional application package
   above the core. The application imports core APIs; core packages never
   import the application.
5. `livepeer-roboflow stream` remains the thin, video-only projection of stock
   `InferencePipeline` adopted by Decision 028. Video-only execution passes the
   original source directly to Roboflow and does not initialize media demux,
   audio, or application coordination.
6. A live-media application may compose either stock video host with either
   audio style: a persistent streaming capability session or bounded audio
   windows executed through stock `ExecutionEngine`. It must not implement a
   third workflow host or a default per-frame `ExecutionEngine` loop.

## Spend and Lifecycle Amendment

One optional live-media application run creates at most one
`LivepeerRuntime`. All Gateway operations in that run, including video-workflow
blocks, bounded audio Workflow calls, and persistent audio reservations, share
that runtime's cancellation and cumulative authorization counters.

Persistent sessions use pipeline-lifetime cancellation and spend scope. Each
open, control, send, receive, and cleanup operation is bounded, but the healthy
session is not terminated merely because one ordinary capability-operation
timeout has elapsed. Every priced authorization uses the existing shared
authorizer; an over-ceiling attempt fails before signer I/O. A selected SDK
surface that cannot enforce the requested spend policy fails before source or
provider work.

This amendment adds no field to the closed `RunLimits` inventory. It clarifies
how its existing lifetime cancellation and authorization state apply to
retained streaming resources. Runtime closure first cancels capability work,
then closes retained sessions exactly once.

A run never changes connection type or audio execution style after the first
paid operation. Such a change could duplicate work, model state, or spend.

## Consequences

- Capabilities are met at their published interaction shape: the current
  diarized transcription runner may use its persistent WebSocket protocol;
  bounded blocks continue through `ExecutionEngine`; SDK-native trickle and
  live-media profiles can be added without changing source adapters.
- Source type, video host, capability, and connection type remain independent
  choices joined by typed contracts rather than application-name branches.
- A/V synchronization is honest application composition over a shared media
  timeline, not a claim that stock Roboflow accepts a live audio input.
- Video-only users retain the exact thin stock path and pay no demux or
  coordination cost.
- Decision 026's deferred connection families become implementable only when a
  concrete installed profile and the public SDK surface justify them. Missing
  public SDK support remains a fail-closed compatibility state; the kit never
  invents a private wire contract.
- Structural tests permanently enforce that core packages import no optional
  coordinator or meeting package.

## Supersessions and Amendments

This decision amends Decisions 021, 026, and 028 only by the boundaries stated
above. It does not revive the session-owned core runtime from Decision 004 or
the runtime-recipe architecture from Decision 005. Those decisions remain
superseded where they conflict with Decision 021.
