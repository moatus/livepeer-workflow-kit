# Streaming Capability Sessions Specification

Status: Adopted — authorized by Decision 029 — Streaming Capability Sessions
and Media Coordination (2026-08-23)
Builds on: Runtime Convergence Specification and Decision 026 — Gateway SDK
Connection Adapters
Scope: capability drivers, `LivepeerRuntime`, Gateway SDK connection adapters,
interface profiles, spend controls, and persistent capability lifecycle

## 1. Purpose

Let an installed Livepeer capability operate in the interaction shape it
actually publishes without turning a persistent protocol into repeated finite
jobs.

A cache-aware transcription runner is the motivating concrete capability. It
accepts ordered PCM frames over one WebSocket, preserves ASR and speaker state,
and emits provisional events before finish. Other Gateway applications use
streamed HTTP, trickle channels, or muxed live media. Connection choice is a
property of the reviewed application profile, not of the media source or the
Roboflow host.

The core must therefore support both forms:

```text
bounded capability input
  -> Livepeer block -> LivepeerRuntime.execute(...)
  -> finite Roboflow block output

incremental capability input
  -> optional application -> LivepeerRuntime.open_stream(...)
  -> retained driver session -> incremental normalized events
```

This specification adds the second form. It does not make streaming sessions
Roboflow blocks, add audio to `InferencePipeline`, or change the finite block
contract.

## 2. Product Invariants

- Dependency direction remains caller → capability driver → application
  client → provider connection adapter.
- The runtime and transport never branch on capability, block, model,
  application, or media-source names.
- A reviewed interface profile selects the connection type and application
  protocol. Network discovery data cannot install executable protocol code.
- Drivers own domain validation, framing, control messages, and normalized
  events. Transports own SDK construction, discovery, payment, retained
  resources, and cleanup.
- SDK sessions, sockets, publishers, subscribers, credentials, signer state,
  and payment objects never cross the provider boundary.
- Ordinary Roboflow blocks still return finite JSON-serializable outputs. A
  persistent session is consumed by an optional application or another
  explicitly authorized host, never hidden in a per-frame block.
- There remains one `LivepeerRuntime` and one `RunLimits` for one application
  run. No transport creates a second wallet, clock, or provider factory.
- Connection or audio-execution fallback occurs only before the first paid
  operation. No paid session silently changes transport.
- Static validation and connection feature detection perform no discovery,
  signer, reservation, or media I/O.

## 3. Interaction Shapes

Connection names describe SDK/application lifecycle, not all the same kind of
streaming. The supported vocabulary remains:

| Connection type | Input shape | Output shape | Product disposition |
|---|---|---|---|
| `buffered_http` | finite | finite | existing executable adapter |
| `multipart_http` | finite | finite | fail closed until the public SDK supports paid multipart |
| `http_stream` | finite request | incremental SSE/NDJSON/bytes | existing executable adapter |
| `persistent_websocket` | incremental duplex | incremental duplex | executable for reviewed profiles |
| `trickle_session` | incremental segmented channels | incremental segmented channels | implement through public SDK primitives |
| `live_media_session` | timestamped muxed media | media and/or events | implement only for a concrete reviewed media profile |
| `byoc_request` | finite control request | finite result | not a media-stream session |
| `async_job` | finite submission | polling/events | not a media-stream session |

Supporting the vocabulary does not mean pretending every connection can carry
continuous audio. A capability profile is executable only when its input,
output, lifecycle, public SDK surface, and spend controls all match an
implemented adapter.

`http_stream` is not full duplex in the current SDK: `call_runner(stream=True)`
sends one finite request and leaves the response open. It is valid for text or
job events and is not a substitute for continuous audio ingress.

The SDK's orchestrator gRPC surface is control-plane behavior, not a generic
application media stream. It is not added as a connection type by this
specification.

## 4. Core Contracts

Names below are normative in responsibility, not necessarily final Python
identifiers.

### 4.1 Streaming driver

A streaming driver is the capability-owned protocol implementation:

```python
class StreamingCapabilityDriver(Protocol):
    driver_id: str

    async def prepare_stream(
        self,
        inputs: Mapping[str, Any],
        *,
        deadline: float,
    ) -> PreparedStream: ...

    async def open_stream(
        self,
        application: StreamingApplicationClient,
        prepared: PreparedStream,
    ) -> CapabilityStream: ...
```

It owns:

- required media encoding, sample rate, channel count, and frame validation;
- application paths and query parameters;
- binary or structured frame encoding;
- ping, finish, flush, and application-specific control messages;
- response-event validation and domain normalization;
- any capability-specific stabilization of provisional results.

It does not own provider discovery, credentials, reservation, payment,
connection retry policy, or source-media acquisition.

### 4.2 Capability stream

The caller receives only a driver-owned domain session:

```python
class CapabilityStream(Protocol):
    async def send(self, item: Any) -> None: ...
    def events(self) -> AsyncIterator[Mapping[str, Any]]: ...
    async def finish(self) -> None: ...
    async def aclose(self) -> None: ...
```

The concrete item type belongs to the driver. For streaming transcription it
is a normalized PCM frame. Every yielded event is domain data validated by the
driver; provider metadata is composed under its existing namespace and cannot
overwrite domain fields.

`finish()` requests a protocol flush and may yield final events through
`events()`. `aclose()` is idempotent and may be called without `finish()` on
cancellation or failure. The stream exposes no SDK session, URL containing a
secret, raw socket, payment object, or unrestricted request method.

### 4.3 Streaming application client

The runtime-selected provider supplies a connection-specific application
client. Its public operations are the smallest safe primitives needed by the
driver, such as ordered byte send, normalized event receive, and finish. The
client may expose immutable application endpoint information only when an
application protocol library genuinely requires it, as with the current
WebSocket connector. It never exposes reservation or payment credentials.

Do not design one universal wire protocol. WebSocket and trickle application
clients may use different internal primitives while returning the same
driver-owned `CapabilityStream` contract.

### 4.4 Runtime entrypoint

Extend the single runtime with one streaming entrypoint:

```python
class LivepeerRuntime(Protocol):
    async def execute(...): ...

    async def open_stream(
        self,
        driver: StreamingCapabilityDriver,
        inputs: Mapping[str, Any],
    ) -> CapabilityStream: ...

    async def aclose(self) -> None: ...
```

`open_stream(...)`:

1. verifies the selected installed bundle/profile and connection status;
2. prepares capability inputs under a fresh operation deadline;
3. selects the configured provider binding without fallback;
4. opens the provider connection through the shared runtime;
5. retains the provider resource for exact-once runtime cleanup;
6. returns only the driver-owned stream.

Endpoint providers may implement a streaming application client when the
configured endpoint publishes the same reviewed protocol. This specification
does not require endpoint/Gateway parity for a connection surface that one
provider cannot supply; capability discovery must report the difference
honestly.

## 5. Gateway Connection Adapters

### 5.1 Reserved WebSocket

The Gateway adapter:

1. reserves one runner through the public SDK;
2. retains its payment and release lifecycle;
3. exposes a safe application URL view to the installed driver connector;
4. closes the application connection and reservation exactly once.

The driver connector speaks the application's documented WebSocket protocol.
For the current diarized runner this means ordered little-endian PCM16 binary
frames, JSON controls, and normalized JSON transcript/speaker events.

The existing bounded WebSocket adapter remains usable by finite Workflow
blocks. Persistent use must not collect all events into one in-memory result or
apply the finite command deadline to the entire healthy session.

### 5.2 Trickle session

The Gateway adapter uses public `reserve_session` and
`create_trickle_channels` surfaces. A reviewed driver declares required channel
names and MIME types. The adapter creates them and exposes safe byte/event
primitives backed by the SDK publisher and reader implementations.

A streaming transcription profile should normally use:

```text
audio-in          application/octet-stream or reviewed audio media type
transcript-events application/x-ndjson
```

Channel sequence, reset, and close behavior remain SDK transport mechanics.
The driver owns the meaning of bytes and JSON events. One logical capability
session may span several HTTP segment connections without resetting model
state.

### 5.3 Live media session

When a concrete capability requires timestamped muxed audio/video, the adapter
may expose the SDK's `MediaPublish`/media-output primitives behind a reviewed
`live_media_session` profile. Audio-only transcription does not justify
uploading video and should prefer WebSocket or trickle PCM.

This adapter is not executable merely because `MediaPublish` exists. A real
installed profile must define its media tracks, codecs/content type, control
surface, outputs, and runner behavior. Until then, the current deferred status
remains correct.

### 5.4 Existing finite and response-stream adapters

`buffered_http` and `http_stream` retain their existing contracts.
`multipart_http` remains fail-closed until the SDK explicitly supports a paid
multipart request. Direct HTTP to a discovered runner is not an acceptable
workaround.

BYOC and async-job adapters are implemented only for concrete capabilities and
are not part of the media-session lifecycle in this specification.

## 6. Spend, Deadlines, and Cancellation

Persistent paid work introduces a different duration, not a second budget.

- One application run creates one `LivepeerRuntime` and one `RunLimits`.
- `RunLimits.max_price_wei`, authorization counters, unpriced authorization
  count, and cancellation apply across finite calls and all retained sessions.
- Every priced authorization passes through the existing thread-safe shared
  authorizer. The first over-ceiling attempt fails before signer I/O.
- A requested numeric ceiling fails before source, discovery, reservation, or
  signer I/O when the selected SDK surface cannot enforce it.
- The explicit unpriced-spend override retains Decision 025 semantics and is
  never inferred from a streaming profile.
- Preparing and opening a stream receive fresh operation deadlines.
- Individual control/send/receive operations have bounded failure detection.
- A healthy persistent session is governed by runtime-lifetime cancellation,
  source/application termination, and Gateway account/payment lifecycle; it is
  not killed when the ordinary per-operation timeout elapses.
- Runtime closure first signals cancellation, prevents new authorization,
  closes driver/application connections, releases reservations, and closes
  provider resources exactly once.

No new `RunLimits` field is authorized. Session ids, connection state, source
time, transcript state, queues, and retry counters remain outside it.

The connection type and audio execution style are frozen before the first paid
operation. A failure after that point is reported; it does not silently start a
second transport or a bounded fallback.

## 7. Validation and Capability Selection

Interface profiles must declare:

- capability and installed driver identity;
- application/offering and API-profile identity;
- interaction mode (`finite` or `streaming`);
- normalized Gateway connection type;
- request/input media type and required framing;
- response/event media type;
- verification status and executable provider bindings.

Static validation resolves the selected profile and performs local feature
detection only. It reports one of:

- executable;
- installed SDK surface unavailable;
- application protocol connector unavailable;
- spend controls unavailable for the requested policy;
- reviewed profile/driver unavailable;
- deferred connection adapter.

Selection precedence is explicit application/profile, then an application
policy outside the core. The runtime does not infer a streaming protocol from
an application name and does not select between finite and streaming cost
shapes.

## 8. Failure Semantics

- Driver/profile/connection mismatch fails before provider and media work.
- Reservation success followed by application-connect failure releases the
  reservation once.
- Invalid incoming event framing fails the capability stream and closes its
  retained connection; raw payloads and secrets are not included in the public
  error.
- A send failure cannot be reported as accepted media.
- A consumer that stops reading events is bounded by the connection's queue
  policy and must not create unbounded memory growth.
- Cancellation unblocks pending send and receive work and closes the runtime.
- Calling `finish()` or `aclose()` more than once has no additional payment,
  release, or protocol effect.
- A connection failure after paid work never triggers an implicit transport or
  provider fallback.

## 9. Development Plan

Each phase is one agent-sized workload. Phases are sequential and land their
tests with the implementation. Automated tests use fake SDK/application
surfaces and make no paid calls.

### Phase 1 — Streaming contracts and retained-runtime lifecycle

Tasks:

1. Add `StreamingCapabilityDriver`, `CapabilityStream`, and the runtime
   streaming entrypoint without changing finite driver execution.
2. Reuse the installed bundle/profile resolution and one runtime factory.
3. Implement runtime retention, cancellation, and close-once behavior with an
   in-memory fake connection.
4. Add structural checks that streaming types carry no SDK or media-source
   objects across the provider boundary.

Acceptance criteria:

1. A fake driver sends at least three inputs and emits an event before finish
   through one retained stream instance.
2. Finite `execute(...)` behavior and all existing stock-host tests remain
   unchanged.
3. One runtime closes a retained stream exactly once on success, driver error,
   cancellation, open failure after allocation, and runtime close without
   finish.
4. Two concurrent finite calls and one retained stream share one authorization
   counter and reject the first over-ceiling attempt before fake signer I/O.
5. `RunLimits` has exactly its already-authorized inventory; no session,
   source, queue, or transcript field is added.

### Phase 2 — Persistent reserved WebSocket

Tasks:

1. Separate the current bounded protocol execution from a retained WebSocket
   application connection while preserving the bounded block path.
2. Connect the reviewed diarized-transcription WebSocket driver to the new
   streaming runtime entrypoint.
3. Keep SDK reservation/payment objects private and make cleanup idempotent.
4. Normalize incremental transcript and speaker events without collecting an
   unbounded session result.

Acceptance criteria:

1. One fake paid reservation owns one WebSocket and one driver/model session
   for at least three PCM frames.
2. At least one normalized transcript event and one speaker event are visible
   before finish.
3. The connection remains healthy beyond one ordinary operation-timeout
   interval; a later send receives a fresh bounded operation scope.
4. Disconnect, malformed event, finish, cancellation, and caller abandonment
   each release the WebSocket and reservation exactly once.
5. A requested ceiling or missing connector fails before the WebSocket opens;
   the runtime never changes to a finite or different connection after payment.

### Phase 3 — SDK trickle session

Tasks:

1. Implement the generic trickle connection adapter with driver-declared
   channel names and MIME types.
2. Wrap SDK publishers/readers behind ordered byte-send and normalized-event
   primitives; do not expose channel credentials or SDK objects.
3. Implement reset, end-of-stream, cancellation, and exact-once channel
   removal/release.
4. Add a local conformance driver that mirrors the streaming transcription
   input/event shape without claiming a production runner profile.

Acceptance criteria:

1. A fake/public-shape SDK creates one input and one JSONL event channel for one
   reservation; multiple transport segments preserve one logical driver
   session.
2. Ordered inputs yield incremental normalized events with bounded memory.
3. Segment rotation does not reset driver session state or duplicate an input.
4. Reset, missing sequence, publisher failure, reader failure, cancellation,
   and finish all produce deterministic errors and exact-once cleanup.
5. The WebSocket driver and trickle conformance driver produce the same
   normalized domain event schema from the same synthetic PCM sequence.
6. No production trickle capability is marked executable until its runner
   protocol is documented and its interface profile is reviewed.

### Phase 4 — Connection matrix and live-media readiness

Tasks:

1. Make capability diagnostics cover every normalized connection type and
   distinguish implemented, SDK-unavailable, profile-unavailable, and deferred
   states.
2. Implement the generic `live_media_session` binding only if a concrete
   reviewed profile exists by this phase; otherwise retain the explicit
   deferred state and conformance-test the boundary.
3. Update catalog and skill references to explain finite, response-stream,
   duplex, trickle, and live-media interaction shapes.
4. Remove connection-type assumptions that equate every persistent profile
   with WebSocket.

Acceptance criteria:

1. Every normalized connection type has a deterministic static status and an
   actionable reason when unavailable.
2. Profiles choose connections by exact declaration; no runtime code compares
   application, task, block, offering, or model names.
3. `buffered_http`, `http_stream`, WebSocket, and trickle permanent tests pass
   together against one runtime/spend implementation.
4. Multipart remains fail-closed unless the installed public SDK explicitly
   advertises its request contract.
5. `live_media_session` is either proven with a concrete profile and SDK-shape
   media test or remains honestly deferred; capability search never overclaims
   it.

## 10. Phase Dependencies

```text
Phase 1: contracts and retained lifecycle
  -> Phase 2: reserved WebSocket
    -> Phase 3: trickle session
      -> Phase 4: complete connection matrix
```

Spec 005 may begin only after Spec 004 Phase 1. Its true-streaming audio phase
depends on Spec 004 Phase 2. Its optional trickle integration depends on Spec
004 Phase 3.

## 11. Non-Goals

- Adding live audio to stock Roboflow `InferencePipeline`.
- A general socket API, user-provided protocol code, or network-installed
  driver.
- Exposing persistent SDK connections to ordinary Roboflow blocks.
- Replacing finite `ExecutionEngine` audio blocks.
- A source adapter, FFmpeg process, A/V timeline, meeting coordinator, event
  store, daemon, or session database.
- Implementing connection families without a public SDK surface or a concrete
  reviewed capability contract.
- Automatic provider, connection, or finite/streaming fallback after payment.
- Paid network calls in ordinary tests.

## 12. Completion Definition

This specification is complete when a capability can retain its real model
state over a profile-selected WebSocket or trickle application connection,
emit normalized events incrementally, share the existing runtime spend and
cancellation state, and close every retained provider resource exactly once —
without changing Roboflow workflow semantics or exposing a second runtime.
