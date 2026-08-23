# Decision 026 — Gateway SDK Connection Adapters

Amended by Decision 029: reviewed persistent WebSocket and trickle profiles may
expose retained capability sessions to optional applications under the shared
runtime spend, cancellation, and exact-once cleanup contract. They no longer
must be collapsed into one bounded result outside ordinary block execution.

## Context

Gateway applications do not all use the same interaction shape. The public
SDK exposes buffered runner calls, streamed runner calls, paid runner
reservations, runner-side proxy/trickle primitives, Scope live-media jobs,
BYOC requests, and training jobs. Capability blocks must be able to use those
surfaces without learning credentials, orchestrator URLs, signer behavior,
payment rules, or SDK object lifecycles.

Two commonly requested shapes are not public SDK connection surfaces today:
`call_runner` does not accept multipart request bodies, and the SDK does not
provide a general WebSocket client. A persistent application first uses the
SDK to reserve a paid runner; its capability driver then speaks that
application's documented WebSocket protocol to the reserved URL.

Some public paid methods also lack the `max_price` and `payment_authorizer`
hooks used by the shared Workflow Kit budget. In particular, legacy LV2V,
BYOC submission, and training submission/payment refresh cannot currently
enforce a caller-requested cumulative ceiling.

## Decision

Add a small, data-driven connection-adapter layer beneath capability drivers.
An interface profile may select one finite connection family. Existing
profiles without an explicit selection retain deterministic inference from
their mode and content type.

The connection families are:

- buffered runner HTTP;
- streamed runner HTTP, bounded as SSE, NDJSON, or bytes;
- reserved persistent application sessions;
- trickle/proxy session primitives;
- Scope live-media sessions;
- BYOC requests;
- asynchronous training jobs.

The runtime owns SDK configuration, discovery, candidate ordering, payment
authorization, the command deadline, cancellation, retry policy, and cleanup.
Adapters must return finite JSON-serializable carriers and must never expose
SDK sessions, sockets, credentials, signer state, or payment objects. Drivers
own request/response schemas and any application-specific WebSocket, stream,
trickle, or media protocol.

Multipart is represented as an explicit compatibility state so profiles can
describe existing applications, but execution fails before network or signer
I/O until the public SDK exposes a paid multipart runner call. Likewise, a
paid SDK method that lacks the shared spend-control hooks fails before network
or signer I/O by default and whenever a numeric ceiling is requested. With no
numeric ceiling, Decision 025's explicit launcher override may permit such a
call, but its result must identify SDK spend as unmetered and unknown. The
override never pretends to enforce a ceiling that the SDK cannot honor.

## Consequences

- New capability shapes are added through a profile, driver, and bundle
  declaration instead of application-name branches in the runtime.
- Buffered and streamed HTTP share SDK routing and payment behavior.
- Persistent and live-media operations have bounded protocols and exact
  cleanup, while live A/V coordination remains outside the generic workflow
  executor.
- Feature detection reports the difference between executable, unsupported by
  the installed SDK, and unsafe under a requested spend policy.
- Moatus multipart applications still require an upstream SDK request-body
  extension; Workflow Kit must not bypass the SDK with private or direct HTTP.

## Deferred Families

The five deleted adapter surfaces -- trickle/proxy primitives, Scope live
media, legacy LV2V live media, BYOC requests, and async training jobs -- remain
valid only as interface-profile vocabulary (`trickle_session`,
`live_media_session`, `byoc_request`, and `async_job`). Workflow Kit does not
implement their adapters until a real profile needs one; selecting one fails
with `gateway_connection_unavailable` and a deferred/not-implemented message.
Decision 029 supplies the authorizing contract when a concrete streaming
profile activates `trickle_session` or `live_media_session`; unsupported or
profile-less families remain deferred.

## Supersessions

This decision amends Decision 021 only to permit generic, bounded connection
and lifecycle primitives in the Gateway transport. It does not make
application-specific live-media coordination part of the core executor. All
other provider, runtime, workflow-portability, and spend-safety boundaries
remain in force.
