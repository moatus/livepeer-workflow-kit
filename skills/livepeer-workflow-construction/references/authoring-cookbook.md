# Authoring Cookbook

Read this ONLY when creating new Roboflow blocks or extending the installed
Livepeer capability surface. Ordinary workflow construction — composing and
running graphs from installed blocks — never needs this file.

## Contents

- Media Kit shortcuts
- Author a Roboflow block
- Capability bundle extension (three paths)
- Provider/access-path migration for an existing operation
- Interface profile review and validation
- Verify without live or paid calls

## Media Kit Shortcuts

Reach for these before building anything of your own:

- `LivepeerRuntime.execute_capability(capability_id, inputs)` — the only
  dispatch surface for paid capability work. Injected, never constructed.
- `run_async_sync` from `livepeer_roboflow.runtime` — bridges the async
  runtime call inside a synchronous block `run`.
- The `livepeer_runtime` init-parameter injection — a block declares the init
  parameter and receives the one runtime created per run; blocks never
  construct providers or read credentials.
- `roboflow_livepeer_blocks/livepeer_gateway_call@v1` — generic,
  profile-driven Gateway call. Use it first; promote to a typed block only
  when reusable support is requested.
- `roboflow_livepeer_blocks/livepeer_local_media_trim@v1` — transcript-guided
  local media trim; no network, no provider.
- `doctor --json`, `describe-block BLOCK_TYPE --json`, and
  `search --offline --json` — verification surfaces for executability,
  connection type, and capability coverage.
- Connection-family selection in interface profiles — protocol choice is
  profile data (Path 3 below), never block code.
- Spend caps — `--max-price-wei` ceilings ride the SDK spend-control hooks;
  unpriced spend needs the launcher's explicit override
  (`references/provider-capabilities.md`).
- Automatic bundle↔manifest cross-validation at plugin load, plus
  `validate_bundle_profile_declarations()` as a pre-install check (below).

## Author a Roboflow Block

A block is a manifest (a pydantic model declaring the `type` discriminator,
input fields, and outputs) plus a `WorkflowBlock` implementation. Follow an
installed example rather than inventing structure:
`roboflow_livepeer_blocks/text_completion.py` is the reference
runtime-injected block, and stock upstream blocks show the plain shape.

- Register blocks through an installed package's `load_blocks()` and name the
  package in `WORKFLOWS_PLUGINS`; no fork and no new registry.
- Declare outputs the workflow can select, and keep response shaping limited
  to those declared outputs.
- A block that performs paid Livepeer work must follow the dispatch contract
  in Path 2 below; blocks with no Livepeer capability need none of it.

## Capability Bundle Extension

Treat the semantic operation as the stable unit. Inspect these sources before
editing:

- `livepeer_roboflow/capabilities/bundles.py` for `CapabilityBundle`,
  `InterfaceProfileDeclaration`, merging, default selection, and cross-link
  validation.
- `schemas/capabilities/interface_profile.v1.json` and
  `capability-manifests/*.interface-profile.json` for the reviewed interface
  contract.
- `roboflow_livepeer_blocks/audio_promotions.py` and
  `roboflow_livepeer_blocks/image_promotions.py` for promoted block patterns.
- `livepeer_roboflow/capabilities/audio_promotions.py` and
  `livepeer_roboflow/capabilities/image_promotions.py` for driver patterns.
- `roboflow_livepeer_blocks/__init__.py::load_blocks()` and
  `livepeer_roboflow/block_catalog.py` for registration and catalog metadata.
- `livepeer_roboflow/capabilities/streaming.py`,
  `LivepeerRuntime.open_stream()`, and
  `livepeer_roboflow_live_media/streaming_audio.py` when the capability retains
  a session across live audio frames. A retained capability stream is not a
  per-frame Roboflow block.

Choose exactly one path.

Package new extensions independently unless Workflow Kit owns the capability.
Reuse Roboflow's existing plugin setting; do not add an entry-point registry or
edit Workflow Kit's built-in bundle list:

```python
# my_media_plugin/__init__.py
from pathlib import Path
from .blocks import MyCapabilityV1
from .bundles import CAPABILITY_BUNDLES

REGISTERED_INITIALIZERS = {"livepeer_runtime": lambda: None}

def load_blocks():
    return [MyCapabilityV1]

def load_livepeer_capabilities():
    # Import lazily so stock Roboflow block discovery cannot create a plugin
    # import cycle through the Workflow Kit extension loader.
    from livepeer_roboflow.extensions import LivepeerCapabilities

    return LivepeerCapabilities(
        bundles=tuple(CAPABILITY_BUNDLES),
        manifest_roots=(Path(__file__).with_name("manifests"),),
    )
```

Install the package and include `my_media_plugin` in `WORKFLOWS_PLUGINS`.
Workflow Kit loads the hook once, merges its declarations with the built-ins,
and uses the same profile validation, runtime, routing, payment, and catalog
paths. Keep the block, driver, profile, and bundle in that package; none should
require a Workflow Kit fork.

Package the manifest files as distribution data (for setuptools, for example,
`my_media_plugin = ["manifests/*.json"]`). Test from an installed wheel or
target directory at least once: importing the source tree alone does not prove
that Roboflow can discover the block or that the interface profiles ship in the
distribution. `extensions/moatus-workflows-plugin/` is the current complete
in-repository example of this installed-package path.

Failures are typed: a `WORKFLOWS_PLUGINS` name that cannot be imported fails
with `workflows_plugin_import_failed`; a loaded bundle without a driver
factory is cataloged as `capability_driver_unbound`; a task block whose
capability has no loaded bundle fails at run time with
`capability_bundle_missing`.

### Path 1: compatible app, existing operation

Use this when the new app has the same semantic operation and an installed
driver can obtain all wire differences from the selected interface profile.
Add its reviewed interface-profile manifest, then add a second declaration for
the existing capability after its base bundle:

```python
CapabilityBundle(
    capability_id=IMAGE_BACKGROUND_REMOVAL_CAPABILITY,
    driver_id=BackgroundRemovalDriver.driver_id,
    block_type="roboflow_livepeer_blocks/livepeer_image_background_removal@v1",
    providers=(GATEWAY_SDK_PROVIDER,),
    profiles=(
        InterfaceProfileDeclaration(
            manifest="compatible-rembg.interface-profile.json",
            app="compatible-rembg",
            api_profile_id=IMAGE_BACKGROUND_REMOVAL_PROFILE,
            offering_id="compatible-rembg",
            connection_type="buffered_http",
        ),
    ),
    default_profile_app="compatible-rembg",
    application_client_binding=GATEWAY_JSON_APPLICATION_CLIENT,
)
```

The merge API requires the duplicate declaration to match `block_type`,
`driver_id`, providers, and application-client binding. The driver's factory
must bind the selected declaration's `app`, `api_profile_id`, and any
profile-owned wire contract together; never select a profile but reserve the
default application. Workflow Kit creates application clients for every
declared profile, so do not add a second app registry. Omit
`default_profile_app` when adding cataloged compatibility without changing the
current default. Do not change the block, provider transports, or runtime
payment logic for this path. If the installed factory is not yet
profile-aware, make that narrow correction and prove both default and explicit
application selection.

### Path 2: genuinely new semantic operation

Add all four owned pieces:

1. Define the public manifest and provider-neutral block in
   `roboflow_livepeer_blocks/`; register it in `load_blocks()`.
2. Define a capability driver with bounded `prepare`, protocol-only `invoke`,
   and domain `normalize` methods in `livepeer_roboflow/capabilities/`.
3. Add a reviewed interface profile under `capability-manifests/`.
4. Add one bundle with a factory that binds the selected profile to the driver:

   ```python
   CapabilityBundle(
       capability_id=NEW_CAPABILITY,
       driver_id=NewCapabilityDriver.driver_id,
       block_type=NEW_BLOCK_TYPE,
       providers=(GATEWAY_SDK_PROVIDER,),
       profiles=(InterfaceProfileDeclaration(
           manifest="new-app.interface-profile.json",
           app=NEW_APPLICATION,
           api_profile_id=NEW_PROFILE,
           connection_type="buffered_http",
       ),),
       default_profile_app=NEW_APPLICATION,
       application_client_binding=GATEWAY_JSON_APPLICATION_CLIENT,
       driver_factory=lambda profile: NewCapabilityDriver(
           app=profile.app if profile else NEW_APPLICATION,
           profile=profile.api_profile_id if profile else NEW_PROFILE,
       ),
   )
   ```

Declare only providers that the driver/application binding truly supports.
The block must request `livepeer_runtime` as an init parameter and dispatch
only through:

```python
from livepeer_roboflow.runtime import run_async_sync

result = run_async_sync(
    self._runtime.execute_capability(NEW_CAPABILITY, capability_inputs)
)
```

Keep response shaping limited to declared Roboflow outputs. This list is the
normative block-prohibition contract for every task block: The block must not
construct a driver or provider, read credentials, embed route URLs, perform
discovery/retries, authorize payment, or enforce prices.

### Provider/access-path migration for an existing operation

Path 1 assumes that the compatible application uses the bundle's existing
provider set and application-client binding. A live offering can instead prove
that an existing semantic block belongs on another access path -- for example,
an existing image-generation block moving from an assumed Gateway application
to an authenticated LOC capability/offering and OpenAI-compatible endpoint
contract. This is not a new semantic operation and is not a reason to create a
second block discriminator.

Keep the installed block and capability ID when their user-facing inputs and
outputs still express the operation correctly. Review the live catalog and a
primary runner/API source, then update the existing interface profile, driver
wire normalization, bundle provider/binding, and centralized runtime client
factory as narrowly as the observed contract requires. The profile owns the
exact application/offering, request and response schemas, connection type,
work unit, and provenance. The block remains provider-neutral and continues to
dispatch only through `execute_capability()`.

If the old and new access paths must both remain supported, prove that the
reviewed profiles can share the same semantic driver and application-client
binding. `CapabilityBundle.application_client_binding` is bundle-wide: do not
merge declarations with incompatible bindings or advertise both providers
merely because both catalogs contain similarly named models. Generalize the
central bundle/runtime binding first, with provider-profile selection tests,
or retain only the path whose contract is actually executable.

Make provider ownership explicit on every declaration with
`InterfaceProfileDeclaration.providers`; this tuple is the runtime selection
authority. Until the profile schema has a first-class provider field, mirror
the same values in `networkBinding.extra.publicProviders` for catalog display
only. Never infer an executable provider from that `extra` field. When one
semantic bundle has provider-specific profiles, select the profile before
constructing the driver, bind the matching application client centrally, and
fail closed if the requested profile and runtime provider disagree. Prove both
directions: each provider selects its own profile, and neither provider can
execute the other's profile.

Endpoint unit bounds and wei ceilings are different safeguards:

- `max_total_units` bounds the work units opened and settled by an LOC job; it
  does not by itself cap the current wei price of each unit.
- `--max-price-wei` is the Gateway SDK native authorization ceiling and must
  not be described as an endpoint price cap.
- Before an authorized endpoint canary, read the exact integer
  `price_per_work_unit_wei` from the authenticated API, multiply it by the
  worst-case unit count, and compare that integer with the user's authorized
  amount. A rounded portal label such as `12.18 Twei` is display information,
  not the exact ceiling.
- When the endpoint transport has no native wei ceiling, catalog price
  preflight is evidence rather than enforcement. Re-read immediately before
  opening the job, fail closed if it exceeds the authorized amount, and report
  the observed price, requested maximum units, actual settled units, and any
  price drift without exposing payment material.

Keep LOC's logical runner contract separate from its paid broker ingress. The
interface profile's `request.path` describes the runner API (for example,
`/v1/images/generations`), while a handoff job returned by `POST /v1/jobs` is
called at `broker_url + /v1/cap`. Record both as `logicalRequestPath` and
`brokerIngressPath` in `networkBinding.constraints`; never append the logical
runner path to `broker_url`. The capability payload still follows the logical
runner schema.

Treat `GET /v1/routes` as a read-only availability diagnostic, not a required
preflight for the job lifecycle. The authoritative bounded execution sequence
is catalog price check, `POST /v1/jobs`, broker `/v1/cap`, then settlement.
Route lookup can time out even when a job can be opened. Conversely, a job
open can return not-found when no route is currently selectable; report that
as live capacity, not proof that the profile contract is wrong.

Once a job opens, always settle it exactly once. If the broker fails before
returning trustworthy work units, settle zero and confirm LOC account activity
shows the matching release before any corrected retry. Do not retry a paid canary
until the observed failure has a focused regression and a concrete fix.

Keep the profile `unverified` until a successful live operation proves the
reviewed request and response contract. Discovery, job opening, or route
selection alone is not that proof.

### Finite block versus retained stream

Do not make a Roboflow block run once per audio frame. A normal finite block
uses `prepare` / `invoke` / `normalize` and dispatches through
`execute_capability()` as shown above. A live capability driver additionally
implements `prepare_stream(inputs, deadline=...)` and
`open_stream(application, prepared)`, returning only a
`CapabilityStream` with `send`, `events`, `finish`, and `aclose`. The optional
live-media application opens that stream once, feeds its `AudioFrame` values,
and runs the stock video workflow in the same source lifecycle.

A semantic capability may support both forms in one profile-aware driver. The
finite block remains the catalog/finite workflow surface; the retained stream
is consumed through `LivepeerRuntime.open_stream()`, not by adding a third
workflow host. Normalize incremental events to bounded mappings and make
`finish` and `aclose` idempotent. Provider reservations, SDK objects, channel
credentials, and open sockets must remain behind the runtime-owned application
client.

### Path 3: exceptional protocol

Use this only when a reviewed application contract cannot use an existing
application-client binding. Add a narrow capability driver and the smallest
protocol adapter/client behind the centralized runtime factory. Keep public
provider policy exactly `endpoint` and `gateway_sdk`; do not create a
model/app-named provider or put task dispatch in a transport. Discovery,
candidate ordering, credentials, payment authorization behavior, retries, and price
enforcement remain runtime/provider responsibilities.

Select `networkBinding.connectionType` in the interface profile rather than
branching on the application name. Families implemented today:

- `buffered_http` for finite JSON/binary application calls;
- `http_stream` for bounded SSE, NDJSON, or byte streams;
- `persistent_websocket` for a paid SDK reservation followed by a
  driver-owned application WebSocket protocol;
- `trickle_session` for a paid public-SDK reservation, a profile-declared
  application start request, ordered `TricklePublisher` input, and bounded
  WebSocket events;
- `multipart_http` only to describe a known multipart contract. It fails
  closed until the public SDK supports multipart application requests.

Deferred vocabulary — `live_media_session` (bounded Scope or legacy
live-media protocols), `byoc_request` (finite BYOC requests), and `async_job`
(bounded submit/poll job protocols) — validates in a profile but fails
execution with `gateway_connection_unavailable` until a kit release implements
it. Never work around a missing family with block-owned or SDK-private HTTP.

When the requested capability needs a currently deferred family, implementing
that family is part of the extension; declaring the profile alone must remain
non-executable. Add the smallest generic, public-SDK-shaped adapter behind
`GatewaySDKAdapterFacade`, expose only driver-safe operations through
`GatewaySDKCapabilityApplicationClient`, update static connection status, and
remove any streaming-profile check that assumes every persistent session is a
WebSocket. The driver declares channel names, MIME types, framing, and event
semantics. The adapter owns SDK reservation, payment, ordered transport,
cancellation, and exact-once release. A hybrid runner that publishes through
trickle and emits events over WebSocket is still one reviewed connection
contract; do not disguise it as `persistent_websocket` merely to pass current
validation.

Legacy profiles infer their connection family from mode and request media
type, but new or edited profiles should declare it. Drivers must bound stream
events/bytes, session duration, job polling, and returned artifacts. SDK
objects and open connections must never appear in block outputs.

Refusal by default applies specifically to SDK methods that lack the
`max_price` and `payment_authorizer` spend-control hooks: such a method is
refused by default and always refused when a numeric ceiling was requested.
With no ceiling, the launcher's explicit `--allow-unpriced-gateway-spend`
override may permit it, and the result must report spend as unknown; never
put this override in a profile or block. Methods exposing both hooks need no
override.

`LIVEPEER_GATEWAY_ORCHESTRATORS` is an operator route overlay whose contract
lives in `references/provider-capabilities.md`. Never place the overlay, a
token, or any provider setting in workflow JSON.

### Interface profile review

Validate every profile against
`schemas/capabilities/interface_profile.v1.json`. Align `app`, `apiProfileId`,
`offeringId`, `networkBinding.capabilityId`, and the declared connection type
with its bundle. Include request and response schemas, a worked example,
provenance, verification, and sweep metadata. Use
`verification.status: unverified` for contracts derived from source or
convention. A reviewed or inferred contract is not a verified profile; mark it
verified only when actual probe provenance and the verified date support that
claim.

`validate_bundle_profile_declarations()` loads the manifests, validates their
schema, and checks the bundle/profile app, API profile, offering, and
capability cross-links. The same check runs automatically at plugin load:
each manifest root declared by a plugin's `load_livepeer_capabilities()` is
validated against that plugin's own bundles, and a failure names the plugin.
To run it before installing, validate your own declarations — pass your
bundles and your manifest directory; the default `bundles=` argument covers
only the built-ins:

```python
from livepeer_roboflow.capabilities.bundles import validate_bundle_profile_declarations
from my_media_plugin.bundles import CAPABILITY_BUNDLES

validate_bundle_profile_declarations(
    "my_media_plugin/manifests", bundles=CAPABILITY_BUNDLES
)
```

### Verification checklist

Keep verification proportional:

1. Validate the packaged profiles against their bundle declarations
   (automatic at plugin load; run the pre-install check above while
   authoring).
2. Confirm `blocks` and `describe-block` show the capability, connection type,
   and any executability reason.
3. Run one stock workflow through the installed plugin with a fake provider or
   SDK. This proves block loading, runtime injection, profile selection, driver
   execution, output selectors, and cleanup in one path.
4. For a retained stream, prove one reservation carries multiple ordered audio
   frames, emits an event before finish, and releases every channel, socket,
   session, and payment resource exactly once on finish, cancellation, driver
   failure, and caller abandonment. Use fakes that match the installed public
   SDK signatures; do not invent a more convenient private shape.
5. When a capability has multiple applications, assert that explicit profile
   selection creates the selected driver contract and reserves the same app.
6. Add one focused failure test for the extension's meaningful unsupported or
   malformed case. Rely on Workflow Kit's existing bundle conflict tests for
   generic duplicate behavior.
7. Run the focused extension test and the smallest existing contract,
   catalog, runtime, and host tests that cover the files or interfaces changed.
   Do not automatically run the repository-wide suite in a dirty shared
   worktree or while other workers are editing it. Run broader lanes only when
   the user requests them or the change has a demonstrated cross-cutting risk;
   do not fix unrelated failures discovered there.

```bash
python3 -m livepeer_roboflow blocks --origin livepeer --json
python3 -m livepeer_roboflow describe-block BLOCK_TYPE --json
python3 -m pytest -q tests/TEST_FOR_THIS_EXTENSION.py
```

All authoring and verification above are offline. Do not run network discovery,
paid workloads, or live canaries as ordinary validation. Do not edit live
evidence or files owned by an active canary. A live probe is a separately
authorized operator action and cannot retroactively make an inferred profile
verified unless its actual evidence is reviewed and recorded.

When the user separately authorizes a live streaming probe, bound both wall
time and spend, use the exact advertised application, and retain evidence that
audio media duration, incremental events, video pipeline predictions, and
exact-once cleanup all occurred in the same live-media run. A successful
reservation or socket connection alone is not transcription proof.

### Trickle sessions and coordinated live proof

For a reviewed hybrid Trickle-input/WebSocket-event application, keep the
contract in profile data: start path and payload, returned input-URL field,
input MIME type and segment size, WebSocket path, event names, acknowledgement
field, and queue/event bounds. The driver converts those fields into a
`TrickleSessionDescriptor` and calls the runtime application client's
`open_trickle_session`; it must not import the SDK or branch on the app name.
The generic adapter alone calls public `reserve_session` and
`TricklePublisher`, opens the profile-declared application channels, applies
operation/cancellation bounds, and releases publisher, socket, HTTP session,
and reservation exactly once.

Use acknowledgement-driven input backpressure: publish one bounded segment,
remember the cumulative byte target, and do not publish the next segment until
the reviewed progress event reports at least that many consumed bytes. Tests
must prove ordered multi-segment delivery, an incremental transcript before
finish, a missing acknowledgement timeout, bounded event handling, malformed
event failure, and exact-once cleanup for normal finish, cancellation, failure,
and abandonment. Match the installed public SDK constructor and method
signatures in fakes.

For a separately authorized synchronized live canary, a reservation or audio
transcript alone is insufficient. Gracefully bound the source duration and,
when needed, rendition size; require at least one real stock
`visual.prediction` before declaring the combined run successful; then retain
incremental and final transcript events, stream statistics, and source/session
cleanup in the same flushed JSONL timeline. Stock video startup can lag audio,
so use a bounded prediction-settle wait instead of ending as soon as the audio
session finishes. Do not repeat a paid canary until an observed failure has a
focused offline regression test and fix.

`extra_bundles` remains a host/test injection seam. Installed extensions should
use `load_livepeer_capabilities()` so normal catalog, validation, and execution
all see the same declarations.
