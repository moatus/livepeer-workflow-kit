# Authoring Cookbook

Read this ONLY when creating new Roboflow blocks or extending the installed
Livepeer capability surface. Ordinary workflow construction — composing and
running graphs from installed blocks — never needs this file.

## Contents

- Media Kit shortcuts
- Author a Roboflow block
- Capability bundle extension (three paths)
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

Choose exactly one path.

Package new extensions independently unless Workflow Kit owns the capability.
Reuse Roboflow's existing plugin setting; do not add an entry-point registry or
edit Workflow Kit's built-in bundle list:

```python
# my_media_plugin/__init__.py
from pathlib import Path
from livepeer_roboflow.extensions import LivepeerCapabilities
from .blocks import MyCapabilityV1
from .bundles import CAPABILITY_BUNDLES

REGISTERED_INITIALIZERS = {"livepeer_runtime": lambda: None}

def load_blocks():
    return [MyCapabilityV1]

def load_livepeer_capabilities():
    return LivepeerCapabilities(
        bundles=CAPABILITY_BUNDLES,
        manifest_roots=(Path(__file__).with_name("manifests"),),
    )
```

Install the package and include `my_media_plugin` in `WORKFLOWS_PLUGINS`.
Workflow Kit loads the hook once, merges its declarations with the built-ins,
and uses the same profile validation, runtime, routing, payment, and catalog
paths. Keep the block, driver, profile, and bundle in that package; none should
require a Workflow Kit fork.

Failures are typed: a `WORKFLOWS_PLUGINS` name that cannot be imported fails
with `workflows_plugin_import_failed`; a loaded bundle without a driver
factory is cataloged as `capability_driver_unbound`; a task block whose
capability has no loaded bundle fails at run time with
`capability_bundle_missing`.

### Path 1: compatible app, existing operation

Use this when the new app has the same request/response semantics as an
installed driver. Add its reviewed interface-profile manifest, then add a
second declaration for the existing capability after its base bundle:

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
`driver_id`, providers, and application-client binding. Omit
`default_profile_app` when adding cataloged compatibility without changing the
current default. Do not change the block, provider transports, runtime payment
logic, or driver factory for this path.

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
- `multipart_http` only to describe a known multipart contract. It fails
  closed until the public SDK supports multipart application requests.

Deferred vocabulary — `trickle_session` (service-side proxy/trickle
protocols), `live_media_session` (bounded Scope or legacy live-media
protocols), `byoc_request` (finite BYOC requests), and `async_job` (bounded
submit/poll job protocols) — validates in a profile but fails execution with
`gateway_connection_unavailable` until a kit release implements it. Never
work around a missing family with block-owned or SDK-private HTTP.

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
4. Add one focused failure test for the extension's meaningful unsupported or
   malformed case. Rely on Workflow Kit's existing bundle conflict tests for
   generic duplicate behavior.
5. Run the focused extension test and then the normal suite.

```bash
python3 -m livepeer_roboflow blocks --origin livepeer --json
python3 -m livepeer_roboflow describe-block BLOCK_TYPE --json
python3 -m pytest -q tests/TEST_FOR_THIS_EXTENSION.py
python3 -m pytest -q tests
```

All authoring and verification above are offline. Do not run network discovery,
paid workloads, or live canaries as ordinary validation. Do not edit live
evidence or files owned by an active canary. A live probe is a separately
authorized operator action and cannot retroactively make an inferred profile
verified unless its actual evidence is reviewed and recorded.

`extra_bundles` remains a host/test injection seam. Installed extensions should
use `load_livepeer_capabilities()` so normal catalog, validation, and execution
all see the same declarations.
