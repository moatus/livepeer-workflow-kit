# Synchronized Media Ingress Specification

Status: Adopted — authorized by Decision 029 — Streaming Capability Sessions
and Media Coordination (2026-08-23)
Builds on: Stock Roboflow InferencePipeline Integration Specification and
Streaming Capability Sessions Specification
Scope: optional source normalization, synchronized media contracts,
Roboflow-video binding, bounded audio windows, and an optional live-media
application above the core

## 1. Purpose

Support synchronized video and audio while preserving the product's stock
Roboflow boundary.

Stock Roboflow `InferencePipeline` is the long-lived video host and does not
inject a source's audio track. Stock `ExecutionEngine` remains the correct host
for bounded audio blocks and finite visual workflows. Some Livepeer audio
capabilities instead publish a persistent streaming protocol and preserve
model state across incoming audio frames.

The required composition is:

```text
one external media source
  -> one synchronized media session and clock
       -> video port -> stock InferencePipeline or bounded ExecutionEngine
       -> audio port -> persistent capability session or bounded windows
  -> timestamped outputs joined by an optional application
```

This is not one hidden A/V Roboflow graph. It is an optional application using
the two stock Roboflow hosts and Livepeer capability transports at their real
boundaries.

## 2. Package and Dependency Boundary

The implementation has two layers.

### 2.1 Core seams

The kit core may provide:

- the existing source-adapter registry and side-effect-free preflight;
- typed media timeline, video-port, audio-port, and discontinuity contracts;
- one PyAV-backed FFmpeg synchronized demux adapter;
- a narrow binding from a video port to stock Roboflow's accepted video-source
  form;
- bounded, timestamp-preserving audio window materialization;
- the streaming capability-session APIs from Spec 004.

These are libraries. They do not choose meeting policy, start two execution
hosts automatically, join transcript/visual meaning, accumulate a transcript,
or expose a daemon.

### 2.2 Optional application

Dual-host orchestration belongs in a separately importable optional
live-media application package. It owns:

- explicit audio-mode and video-host policy;
- lifecycle ordering across source, video host, audio consumer, and runtime;
- normalized event projection and timeline joining;
- meeting-specific accumulation or synthesis built on those events;
- its own command/API, separate from `livepeer-roboflow stream`.

The application imports the core. No module under the core workflow, runtime,
capability, block, CLI, or ingest packages may import the application. A
permanent structural test enforces that direction.

`livepeer-roboflow stream` remains exactly the thin video-only projection from
Spec 003. The application must not route or monkey-patch that command.

## 3. Four Independent Axes

The design keeps these choices independent:

1. **Source adapter** — how media is acquired or normalized.
2. **Video host** — stock `InferencePipeline` or stock `ExecutionEngine`.
3. **Audio capability** — the installed semantic transcription/analysis
   driver or bounded audio workflow.
4. **Capability connection** — WebSocket, trickle, live media, HTTP, or other
   profile-declared connection implemented by the Gateway layer.

Source adapters never inspect a workflow, capability, application/offering,
provider, or Gateway connection. Capability connections never inspect source
schemes or video-host choice. The optional application is the only layer that
selects one item on each relevant axis.

## 4. Preserve the Thin Video-Only Path

If no audio consumer is requested:

```text
source reference -> existing stock InferencePipeline integration
```

The source is passed directly to stock Roboflow exactly as in Spec 003. No
FFmpeg/PyAV demux, source adapter, media timeline, audio queue, application
runtime, or alternate video binding is initialized.

This rule applies to the core `stream` command and direct Python use. Optional
source preflight remains separately callable and does not become mandatory.

Synchronized demux is activated only by an explicit live-media application
request for audio or another additional timed track.

## 5. Media Contracts

Names are normative in responsibility, not necessarily final Python names.

### 5.1 Source adapter

Evolve the existing ingest registry rather than adding a second registry:

```python
class MediaSourceAdapter(Protocol):
    adapter_id: str

    def matches(self, source: SourceSpec) -> bool: ...
    def requirements(self) -> AdapterRequirements: ...
    def preflight(
        self,
        source: SourceSpec,
        context: SourceContext | None = None,
    ) -> PreflightResult: ...
    def open(self, source: SourceSpec, context: SourceContext) -> MediaSession: ...
```

An adapter owns source-specific acquisition, authentication references,
listener readiness, demux startup, and exact-once cleanup. It emits normalized
ports and status; it owns no provider, workflow, transcript, or meeting state.

Credentials are passed by reference through application/runtime configuration
and are never serialized into a source plan, event, workflow, or command
output.

### 5.2 Timeline

```python
@dataclass(frozen=True)
class MediaTimeline:
    timeline_id: str
    origin_utc: datetime
    time_base: Fraction
```

Every timed item additionally carries:

- `source_id`;
- monotonic `sequence`;
- `start_ns` and `end_ns` in the common timeline;
- `discontinuity_id`;
- original source PTS/time-base fields when available.

Integer nanoseconds or an exact rational representation are used internally.
Floating-point seconds are a presentation field only.

### 5.3 Video port

```python
class VideoPort(Protocol):
    roboflow_reference: str | int | Callable[[], VideoFrameProducer]
    timestamp_quality: Literal["source_pts", "fixed_rate", "wall_clock"]
    timestamp_mapper: FrameTimestampMapper
```

The mapper correlates stock Roboflow `frame_id`/metadata with authoritative
source PTS. For variable-frame-rate input or reconnects, its sidecar mapping is
authoritative; stock fixed-rate/wall-clock frame timestamps alone are not
claimed as exact source PTS.

### 5.4 Audio port

```python
@dataclass(frozen=True)
class AudioFrame:
    source_id: str
    sequence: int
    start_ns: int
    end_ns: int
    discontinuity_id: int
    pcm: bytes
    sample_rate: int
    channels: int
    sample_format: str

class AudioPort(Protocol):
    def frames(self) -> AsyncIterator[AudioFrame]: ...
```

The adapter normalizes audio once to the declared port format. A capability
driver may require further bounded preparation, but multiple consumers must
not independently reopen the external source.

### 5.5 Media session

```python
class MediaSession(Protocol):
    timeline: MediaTimeline
    video: VideoPort | None
    audio: AudioPort | None
    status: AsyncIterator[MediaStatus]

    async def aclose(self) -> None: ...
```

One `MediaSession` owns one external source open. Cleanup is idempotent. It is a
context-managed resource, not a globally addressable session record or session
manager.

## 6. Versioned Roboflow Video Binding

The pinned stock Roboflow source accepts a callable returning
`VideoFrameProducer`, although the experimental
`InferencePipeline.init_with_workflow(...)` annotation does not document that
form. Isolate this seam in one `RoboflowVideoBinding`.

Binding modes:

- `producer` — primary synchronized mode. Supply one callable producer backed
  by the shared demux and maintain the frame-id/source-PTS sidecar.
- `local_uri` — compatibility fallback. Supply a local relay URI accepted by
  stock Roboflow when the pinned producer seam is unavailable.

The application may select the fallback only before execution. It must report
the selected binding in validation/start status and must not switch after a
paid operation or partial prediction.

A permanent test imports the installed pinned `inference` package, passes the
callable through the public `InferencePipeline.init_with_workflow(...)`
initializer, processes at least three frames, and proves one persistent stock
workflow engine. An inference-version upgrade must change the pin, binding,
and compatibility test together. No private Roboflow pipeline API or vendored
checkout is used.

## 7. Video Hosts

### 7.1 Long-lived video

The standard live-media path passes `VideoPort.roboflow_reference` to stock
`InferencePipeline`. Roboflow retains ownership of frame scheduling, buffering,
workflow execution, block persistence, prediction callbacks, and termination.
The binding enriches outer prediction records with source PTS; it does not
rewrite workflow outputs.

### 7.2 Finite video

An application may execute an explicitly bounded image or selected frame
through the existing stock `ExecutionEngine` path while audio is windowed or
streaming. The selected frame carries the same timeline metadata in the outer
application event.

This permission does not authorize a core or default application loop that
feeds every live frame to repeated finite `ExecutionEngine` runs. Continuous
sequential video belongs to `InferencePipeline`. Any application-specific
snapshot trigger or sampling policy remains outside the core and explicit to
that application.

## 8. Audio Consumers

The optional application binds one audio port to exactly one explicit audio
style for v1.

### 8.1 Persistent streaming

The application opens a Spec 004 `CapabilityStream` using an explicitly
selected streaming profile, sends ordered `AudioFrame` data, and consumes
incremental normalized events. The driver converts the normalized audio frame
to the application protocol; the source adapter never speaks WebSocket,
trickle, or runner-specific controls.

For the existing diarized transcription runner, event-relative sample time is
anchored to the first audio frame's common-timeline `start_ns`. Continuous
sample count is valid only within one `discontinuity_id`.

### 8.2 Windowed execution

The bounded consumer groups consecutive audio frames into immutable windows:

```python
@dataclass(frozen=True)
class AudioWindow:
    source_id: str
    sequence: int
    start_ns: int
    end_ns: int
    discontinuity_id: int
    path: Path
```

Each materialized WAV/file is passed as an ordinary input to an installed
bounded audio workflow through stock `ExecutionEngine`. The application may
execute windows concurrently within an explicit bound; outputs are reordered
by timeline before presentation when necessary.

The application invokes stock `ExecutionEngine` directly with the same public
`livepeer_runtime_init_parameters(...)` mapping used by the other hosts. It
does not spawn `livepeer-roboflow run` per window and does not ask the finite
CLI path to construct another runtime. One application runtime is therefore
shared by all mixed video and audio workflow executions.

Window duration and overlap are application launch policy, never workflow JSON
or source-adapter behavior. Temporary files are removed after the workflow has
consumed them unless the application explicitly requests a retained artifact.

### 8.3 Explicit policy

V1 supports:

```text
windowed   default; require a bounded audio workflow
stream     opt-in; require an executable persistent profile
off        no audio consumer
```

There is no `auto` mode in v1. Streaming and windowed execution have different
state, latency, failure, and spend shapes. A later auto policy must resolve and
display its exact profile, connection, and cost shape during validation before
source or paid work.

The application never switches style after the first paid operation.

## 9. Backpressure

Video continuity must not depend on audio inference speed.

- The demux path never waits for the audio consumer.
- Audio first enters a bounded in-memory handoff.
- When memory pressure reaches its limit, ordered audio spills to a bounded
  application-owned disk spool.
- The audio consumer drains memory/spool in source sequence order.
- On spool exhaustion or unrecoverable write failure, the application emits a
  `media.gap` event with the lost interval, increments `discontinuity_id`, and
  applies Section 10. Loss is never silent.
- Video continues through its stock pipeline subject only to Roboflow's own
  buffering/drop policy.
- Queues and spool limits are launch configuration with safe bounded defaults;
  they are not workflow inputs.

The spool is local recoverable run state, not a durable event store or session
database. It is deleted on orderly cleanup after its contents are consumed.

An adversarial test uses a deliberately stalled audio consumer and proves
video predictions continue while audio spills, with no unbounded memory growth.

## 10. Discontinuities and Reconnection

A discontinuity occurs when source PTS resets, ordered audio is lost, the
source reconnects, or the adapter cannot prove continuous media time.

V1 behavior is explicit:

1. close the current audio window at the last continuous sample;
2. emit `media.discontinuity`/`media.gap` with old and new identifiers and the
   known interval;
3. increment `discontinuity_id`;
4. finish or close the current streaming capability session;
5. open a new streaming capability session anchored to the first new audio
   frame;
6. keep visual and transcript events separated by discontinuity in the
   timeline joiner.

V1 does not insert unbounded silence to preserve a cumulative runner counter.
Silence may only represent a short, measured capture interval when explicitly
declared by the adapter and covered by a conformance test.

A future runner may add an additive timeline-anchor/resume control. A profile
may use it only when documented and verified. Existing WebSocket runners remain
compatible by using the restart rule above.

Source reconnection remains owned by stock Roboflow where a direct source is
used. In synchronized producer mode the binding/adapter reports source failure
through the stock source contract and participates in stock restart by creating
a fresh producer; the optional application applies the audio discontinuity
rules. It does not add an independent infinite retry supervisor.

## 11. Runtime, Spend, and Startup Ordering

One optional application run creates at most one `LivepeerRuntime` when any
selected video or audio path contains a Livepeer capability. Native-only video
plus audio-off creates none.

The same runtime is injected into mixed stock video hosts and used for bounded
or persistent audio capability work. Its cancellation and authorization state
therefore covers the whole application run.

Startup ordering:

1. parse application options and workflow JSON;
2. statically validate workflows, source shape, selected capability/profile,
   connection availability, and requested spend policy;
3. fail closed here on missing SDK/connector/spend-control support — before
   source, network discovery, signer, or reservation work;
4. run side-effect-free source preflight;
5. create the one runtime if required;
6. open the media source and prove required tracks are present;
7. open the selected paid audio session, if any;
8. start the stock video host;
9. run until finite EOF, explicit stop, or terminal failure;
10. stop producers, finish/cancel audio, terminate/join the stock host, and
    close the runtime once.

Source acquisition precedes paid reservation so a missing media track does not
spend on an unusable session. Static spend compatibility still fails before
the source opens.

## 12. Application Events and Timeline Join

The optional application emits JSON Lines. Every record contains:

- `schema_version`;
- `run_id`, `source_id`, and `timeline_id`;
- `discontinuity_id` and event sequence;
- `event_type`;
- `start_ns` and `end_ns` when timed;
- provisional/final state when meaningful;
- normalized payload;
- safe namespaced provider metadata when present.

Minimum event families:

```text
media.started
media.gap
media.discontinuity
visual.prediction
transcript.segment
speaker.update
audio.window.completed
media.error
media.summary
```

The complete serialized Roboflow video output is nested unchanged in
`visual.prediction`. Transcript/speaker payloads are the driver's normalized
domain data. The joiner correlates time intervals and never mutates either
source event.

Meeting summarization or action-item extraction is a downstream finite
Roboflow workflow over accumulated, bounded application inputs. It is not
source, transport, or timeline behavior.

## 13. V1 Source Scope

V1 adds one synchronized source implementation: a PyAV-backed FFmpeg demux
adapter for a URI/file that already contains audio and/or video. It covers the
protocols supported by the installed backend, including ordinary file, HTTP,
HLS, RTMP, RTSP, and SRT inputs where locally available. This is one primary
decoder implementation, not parallel PyAV and subprocess decoders. A small
ffmpeg relay process is permitted only for the Section 6 local-URI
compatibility fallback.

Existing direct and listener adapters may remain as optional preflight/source
resolution utilities, but this specification does not require them to become
synchronized production paths in v1.

Fast-follow adapters, each requiring its own focused implementation and tests:

- managed MediaMTX publisher/listener ingress for OBS/browser/WHIP;
- synchronized screen plus microphone capture using one monotonic clock;
- platform-specific capture connectors.

WebRTC/VDO.Ninja signaling, browser permissions, TURN infrastructure, and
multi-source clock recovery are explicit non-goals for v1.

## 14. Application Surface

The core commands remain:

```text
livepeer-roboflow run     # stock finite ExecutionEngine
livepeer-roboflow stream  # thin stock InferencePipeline, video only
```

The optional application exposes its own command, name determined by its
package. Its minimum semantic inputs are:

```text
SOURCE
VIDEO_WORKFLOW
audio-mode=windowed|stream|off
bounded AUDIO_WORKFLOW when windowed
streaming AUDIO_CAPABILITY/PROFILE when stream
normal provider, timeout, and Gateway spend options
bounded queue/spool settings
JSONL output
```

V1 defaults to `windowed`; `stream` is explicit. Validation reports the exact
video host, audio style, capability profile, connection type, source adapter,
video binding, and spend policy before execution.

The application configuration is not Roboflow workflow JSON and is never
presented as a pack runtime or recipe. Portable workflows remain independently
valid and executable through the stock hosts.

## 15. Required Execution Matrix

| Video path | Audio path | Required support |
|---|---|---|
| stock `InferencePipeline` | persistent capability stream | primary true-streaming meeting path |
| stock `InferencePipeline` | windowed `ExecutionEngine` | primary bounded-block fallback |
| stock `InferencePipeline` file mode | either audio path | recorded temporal media |
| bounded stock `ExecutionEngine` image/frame | windowed audio | finite application composition |
| bounded stock `ExecutionEngine` image/frame | persistent audio | explicit application snapshot during live audio |
| no video | either audio path | audio-only media |
| stock `InferencePipeline` | audio off | existing core path, with no media-session activation |

The matrix proves orthogonality; it does not require every combination to be a
public v1 CLI option. Continuous video always uses `InferencePipeline`.

## 16. Development Plan

Each phase is one agent-sized workload. Each phase lands implementation and
permanent tests together and leaves the offline suite green.

### Phase 1 — Typed media contract and synthetic conformance source

Tasks:

1. Evolve `SourcePlan`, `AudioTap`, and `SourceContext` into the typed timeline,
   media-session, video-port, and audio-port contracts without adding a second
   registry.
2. Preserve existing source preflight compatibility where practical and mark
   replaced fields explicitly deprecated rather than maintaining two runtime
   models indefinitely.
3. Add a deterministic finite A/V fixture with a visible flash and audio click
   at the same known source PTS plus a second fixture containing a timestamp
   discontinuity.
4. Add idempotent context-managed cleanup and typed status reporting.

Acceptance criteria:

1. One adapter open yields video and audio ports with the same timeline id and
   matching flash/click timestamps within one video-frame duration.
2. Instrumentation proves the external fixture/source is opened exactly once.
3. Every frame and audio item has monotonic sequence, integer time bounds, and
   a discontinuity id.
4. The discontinuity fixture emits exactly one explicit discontinuity and
   never represents it as continuous media.
5. Existing core `stream` tests prove no ingest/media type is imported or
   initialized on the video-only path.
6. Core packages import no optional coordinator/application package.

### Phase 2 — General A/V demux and non-blocking audio spool

Tasks:

1. Replace/upgrade `FfmpegFanoutAdapter` with one PyAV-backed FFmpeg
   synchronized demux implementation that emits both ports from one upstream
   open.
2. Normalize audio to a declared PCM format while retaining original PTS.
3. Implement bounded memory handoff, bounded disk spill, cleanup, and gap
   reporting.
4. Treat file EOF, source error, missing track, cancellation, and process exit
   distinctly.

Acceptance criteria:

1. File and local-published stream fixtures each open once and produce both
   ports without a second decoder or source connection.
2. A stalled fake audio consumer causes disk spill while at least three later
   video frames remain available; the demux path never waits for the consumer.
3. Spool exhaustion emits one bounded `media.gap`, increments discontinuity,
   and does not silently discard audio.
4. Missing requested audio fails before paid session creation; video-only use
   still takes the direct Spec 003 path.
5. Success, source failure, consumer failure, and cancellation remove temporary
   spool data and terminate/join owned processes exactly once.

### Phase 3 — Pinned Roboflow video binding

Tasks:

1. Implement producer mode behind one `RoboflowVideoBinding` using only the
   installed stock public initializer and `VideoFrameProducer` contract.
2. Maintain a thread-safe frame-id/source-PTS sidecar for outer prediction
   enrichment.
3. Implement the local-URI compatibility fallback without making it the
   default.
4. Keep all stock scheduling, workflow execution, prediction dispatch, and
   termination in `InferencePipeline`.

Acceptance criteria:

1. The installed pinned `InferencePipeline.init_with_workflow(...)` accepts the
   producer binding and processes at least three frames through one persistent
   stock workflow engine.
2. Prediction records correlate to original source PTS, including
   variable-frame-rate input, without rewriting Roboflow outputs.
3. An incompatible producer seam fails validation or selects the declared
   local-URI fallback before execution; there is no mid-run switch.
4. A `SOURCE_ERROR` followed by stock reconnection creates a fresh producer,
   emits an audio discontinuity, and continues video predictions without
   orphaning the prior audio session.
5. The binding imports no private/vendored Roboflow pipeline implementation
   and implements no frame scheduling or workflow loop.

### Phase 4 — Timestamped bounded audio consumer

Tasks:

1. Implement fixed-duration/overlap window policy in the optional application
   using the core audio-window materializer.
2. Execute each window through the existing stock finite workflow path with
   the one application runtime.
3. Normalize window results into timeline events and remove temporary inputs.
4. Prove the audio consumer can run beside either stock video host.

Acceptance criteria:

1. At least three consecutive windows execute through stock `ExecutionEngine`
   while one stock `InferencePipeline` remains alive and preserves block state.
2. Window time bounds cover source samples exactly according to the declared
   overlap policy and never cross a discontinuity.
3. Results completing out of order are emitted/joined by source time without
   changing their domain payloads.
4. The same consumer runs beside one explicitly bounded visual
   `ExecutionEngine` invocation with no custom continuous frame loop.
5. Temporary windows and the one runtime close exactly once on success,
   workflow failure, and interruption.

### Phase 5 — True-streaming audio and optional application command

Tasks:

1. Bind the audio port to Spec 004's reviewed diarized-transcription WebSocket
   profile with `audio-mode=stream`.
2. Anchor runner sample-relative events to the common media timeline and apply
   the restart-on-discontinuity rule.
3. Implement the optional application lifecycle, JSONL event projection, and
   explicit validation report.
4. Keep the core `stream` parser and behavior unchanged.

Acceptance criteria:

1. Video predictions, transcript segments, and speaker updates are emitted
   before finish from one synchronized source; flash/click-correlated results
   fall within the declared tolerance.
2. One source, one `InferencePipeline`, one streaming capability session per
   continuous interval, and at most one `LivepeerRuntime` exist during the run.
3. `audio-mode=stream` fails before source/provider work when its profile,
   connector, or requested spend controls are unavailable.
4. A synthetic gap closes the old audio session, increments discontinuity,
   starts one new session, and never joins events across the boundary.
5. Source failure/reconnection still follows stock pipeline semantics with an
   audio session attached and leaves no socket, task, process, spool, or SDK
   reservation alive.
6. The application never changes to windowed mode or another connection after
   paid work begins.
7. A structural test proves core packages import nothing from the application,
   and core `livepeer-roboflow stream --help` exposes no audio/coordinator
   options.

### Phase 6 — Meeting flow migration and honest product surface

Tasks:

1. Rebuild meeting capture as configuration/examples over the optional
   application, portable video workflow, and installed audio capability.
2. Make `windowed` the documented default and true streaming an explicit
   opt-in profile.
3. Remove or archive competing all-in-one meeting harnesses, source/session
   blocks, and claims that one Roboflow graph receives synchronized live A/V.
4. Update the skill/catalog documentation to distinguish source adapter,
   Roboflow host, audio style, capability, and connection.

Acceptance criteria:

1. A clean user can validate and run a finite local meeting fixture in
   windowed mode without credentials using fake capability clients.
2. A separate offline test runs the same source/video workflow through the
   streaming audio contract and produces the same normalized event families.
3. Meeting configuration contains no credentials, provider objects, runtime
   recipe, block registry, source/capture block, or transport implementation.
4. Exactly the stock `run` and `stream` commands remain core workflow hosts;
   the optional application is clearly labeled composition above them.
5. No production or documented path points to the retired meeting/session
   harness as the main product flow.

## 17. Phase Dependencies

```text
Spec 004 Phase 1
  -> Phase 1: media contracts
    -> Phase 2: synchronized demux/spool
      -> Phase 3: stock video binding
        -> Phase 4: bounded audio
          -> Spec 004 Phase 2
            -> Phase 5: true-streaming application
              -> Phase 6: meeting migration
```

Spec 004 Phase 3 may add trickle as another selected audio connection after
Phase 5 without changing any source, timeline, video-host, or application-event
contract.

## 18. Non-Goals

- Modifying or forking Roboflow.
- Claiming that stock `InferencePipeline` injects live audio.
- Adding audio, source, PCM, session, transcript-output, or A/V coordinator
  blocks to conceal application composition.
- Changing the core `stream` command into a media/session command.
- A custom workflow engine, custom continuous video loop, pipeline manager,
  daemon, control API, session database, or durable event platform.
- Automatic audio-mode, provider, or transport selection in v1.
- Silent frame/audio loss, unbounded queues, or silence insertion across an
  unknown discontinuity.
- MediaMTX management, screen/microphone capture, WebRTC/VDO.Ninja, TURN,
  browser permissions, multi-source clock recovery, or publication in v1.
- Implementing every SDK connection family without a concrete reviewed media
  capability.
- Starting model-runner containers or making paid calls in ordinary tests.

## 19. Completion Definition

This specification is complete when one synchronized source can drive stock
Roboflow video execution and either a persistent or bounded Livepeer audio
capability on one honest timeline; video-only execution remains byte-for-byte
on the thin Spec 003 path; slow or discontinuous audio cannot stall or silently
corrupt video; and all dual-host policy remains in an optional application
that the core never imports.
