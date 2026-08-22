# Advertised Capability Phase 5 Image Live Evidence

Date: 2026-08-20

This note records the deliberately capped `rembg-bg-remove` canary requested
after the capability-bundle runtime path and operator orchestrator override
were implemented. It is not a gate or a verification claim. Candidate URLs,
signer values, headers, payment envelopes, and response bodies are omitted.

## Read-only discovery

The public `doctor` command ran with the repository composite token expanded
only in process memory, the operator orchestrator override, an exact
`rembg-bg-remove` filter, and an 8-second timeout. Its sanitized projection
reported:

- one total, exact-application, eligible, and projected candidate;
- `single_shot` execution mode;
- `5970619854 wei/seconds`, replacing the earlier observation of
  `6004723411 wei/seconds`;
- zero cursor-next and runner-call operations;
- no application request, payment operation, or paid side effect.

The doctor retained an overall `application_not_reviewed` status because its
historical reviewed-app allowlist still names the M5 text application. The
candidate counts and price projection nevertheless establish the requested
exact read-only route preflight for this user-authorized inferred-contract
canary.

## Stock workflow canary

The fixture was a generated valid 2-by-2 RGB PNG. A portable one-block
Roboflow workflow selected
`livepeer_image_background_removal@v1`, passed installed-stock validation, and
exported only normalized artifact metadata, content type, and sanitized
provider metadata. Both command invocations used `gateway_sdk`, an 8-second
timeout, and a command-wide total authorization ceiling of
`60000000000 wei`, below the user-authorized aggregate ceiling of
`1000000000000 wei`.

Attempt accounting:

- Command attempt 1 failed before provider construction/application I/O with
  `livepeer_runtime_missing`. The deferred runtime proxy forwarded `execute`
  but not the capability-bundle `execute_capability` method. The public cost
  envelope conclusively reported `authorized_wei=0` and `paid_wei=0`.
- The proxy interface was corrected and covered by a real stock-engine
  regression. The sole corrected retry reached the provider and failed with
  `provider_transport_failed` wrapping `LivepeerHTTPError`. No further retry
  was made.

Only the retry performed an application attempt. It produced no block output
or artifact. The CLI emitted a zero-cost failure envelope, but that generic
envelope currently substitutes prepayment cost for `FiniteWorkflowError`
failures and does not preserve the runtime authorization counter. Therefore
actual authorized and paid wei are unknown, charge may have occurred, and the
only defensible bound is the command-wide `60000000000 wei` authorization
ceiling.

## Classification

An unsigned, read-only metadata follow-up against the selected candidate found
the app health check available and the app-relative OpenAPI document absent.
This supports a provider transport/request-path contract blocker. Routing and
price enforcement passed far enough to select the exact priced candidate; the
local driver encoded the PNG before transport; response-schema normalization
and runner output could not be assessed because no response reached the
driver.

The `rembg-bg-remove` interface profile remains `unverified`. Its live status
is `failed_provider_transport`, and neither its inferred request schema nor its
worked response example is promoted to verified provenance.
