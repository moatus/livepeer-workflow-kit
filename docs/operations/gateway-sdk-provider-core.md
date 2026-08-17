# Historical Gateway SDK 1.x Provider Core (M2)

> Historical evidence only. This is not a current execution guide. Decision
> 020 removed kit-owned zero-retry and reserved-session restrictions from the
> product path; use `finite-text-completion-workflow.md` for the current M5
> canary.

M2 replaces the pre-1.0 reserved-session shim with an SDK-1.x-native provider
core behind the existing provider-neutral capability boundary. M2 itself did
not add a typed request profile. M3 now adds the direct `text.completion`
profile described in `gateway-sdk-text-completion-canary.md`; it still adds no
Roboflow block or paid/live path.

## Public SDK surface

The core uses these `livepeer_gateway` 1.x package exports only:

- `runner_selector(...)` and the cursor's public `candidates` property for
  read-only, ordered discovery;
- `LiveRunnerInstance` as the exact selected single-shot/reservation target;
- `call_runner(...)` for one operation and SDK-owned payment-challenge
  behavior;
- `LiveRunnerCallResult` for JSON or `content`/`content_type` results;
- `LiveRunnerSession` for a retained fixed-price reservation; and
- `await session.aclose()` exactly once for every reserved terminal path.

No private SDK field, generic object serializer, cleanup-method probe, payment
header, or credential object crosses the provider-neutral result boundary.
Runner JSON also cannot replace provider-owned metadata or lifecycle state.
For gateway execution, provider metadata and session state are applied after
normalization. Control-shaped runner fields—including payment, receipt,
settlement, Decision 013, cleanup, session, fallback/retry, candidate,
application, and price claims—are recursively confined under
`data.non_authoritative_runner_claims`. Legitimate application data remains
available, while endpoint metadata extensions remain compatible and immutable
registry fields win on conflicts.

## Mode, budget, and retry rules

Mode is attributable to typed profile metadata and live SDK discovery. A
profile/discovery application or mode mismatch, absent or ambiguous mode,
missing price, unsupported price currency/unit, absent comparable wei ceiling,
or exceeded budget fails before the application operation. The selected
candidate's public `app` is the normalized application identity. Budget
preflight replicates the SDK's exact Decimal `1.012` discovery-price padding
and compares the padded authorization ceiling, not the unpadded estimate. A
USD-only ceiling cannot be compared to a wei discovery price in M2 and
therefore fails closed.

Those historical kit-owned retry and single-candidate rules are superseded.
Decision 020 preserves the official SDK defaults and reports retry count and
maximum as unknown because SDK 1.0 does not expose them. The cumulative signer
ledger reports each authorization attempt directly.

Single-shot retains no SDK session and reports cleanup as not applicable.
Reserved fixed-price execution creates the exported session, sends application
traffic to its `app_url`, and closes once on success, application failure,
timeout, cancellation, or cleanup failure. Cancellation propagates after
cleanup.

## Focused SDK blocker

`livepeer-gateway` 1.0 does not expose a single ergonomic public primitive that
both:

1. reserves an exact already-discovered metered candidate with the product's
   zero-additional-challenge bound; and
2. transfers ongoing funding ownership to the returned `LiveRunnerSession`.

The public `reserve_session()` selects again and does not accept the challenge
bound. The exported `LivePaymentSession`, its public `run_payments()`,
`LiveRunnerCallResult.payment_session`, and the public `LiveRunnerSession`
lifecycle can be composed by the product, but SDK 1.0 does not attach such a
product-owned funding task to an exact-candidate session through one public
operation. M2 deliberately does not implement that new lifecycle policy and
does not use the private SDK attachment method. It supports exact fixed-price
reservations and returns `sdk_reserved_metered_primitive_unavailable` before a
metered reservation.

The non-published upstream issue/patch proposal is
`docs/proposals/livepeer-gateway-metered-reservation-ergonomics.md`. No Decision
014 is created in M2. Before M6, Decision 014 is required only if the product
chooses to defer a public-API-only, product-owned metered funding composition
instead of implementing it. Bounded/streaming audio remains M6 work.

For a fixed-price 402 exchange, SDK 1.0 intentionally returns
`payment_session=None`; the public `LiveRunnerCallResult.session_id` retains the
challenge's manifest identity while the response JSON has no matching
`data["session_id"]`. Payment is observed only when the public `payment_session`
is non-null or a non-empty result `session_id` differs from the defensively
normalized JSON `data["session_id"]`. Only the latter identity's SHA-256 is
emitted as a manifest identity. An unchallenged free call has no payment
identity, and an unchallenged fixed reservation whose two public session IDs
match retains only an ordinary hashed reservation identity. None of these
observations is a Decision 013-verifiable receipt.

The accepted Phase 2 evidence producer remains byte-identical to its bound
revision. Its historical callbacks enter only the explicit
`InjectedOfflineGatewaySessionTransport` compatibility boundary permitted by
Decision 003. That offline-only facade is separate from the SDK-native adapter:
construction with `sdk=` and `from_installed_sdk()` return the production
transport directly, without callback dispatch or SDK method-name reflection.
The M2 gate executes the producer's `_offline_gateway_parity()` directly as
well as its importer regressions.

## Safe local validation

Install the `gateway` extra on Python 3.12+ (or install the official local SDK
checkout and its declared dependencies), then run:

```bash
python3 gates/gateway-sdk-primary/run_m2.py --json
```

The gate roots its own repository imports and recursively invokes this exact
documented command in a scrubbed environment with no `PYTHONPATH`,
`PYTHONHOME`, or virtual environment. The child must run the direct accepted
Phase 2 `_offline_gateway_parity()` producer path and return green. A normal
non-editable SDK installation is still the declared prerequisite; no editable
kit or SDK `.pth` file is used.

The M2 T1 fixture binds only ephemeral `127.0.0.1` sockets. Its signer returns
inert strings for the SDK's 402 protocol path; it has no wallet, ticket,
clearinghouse, model, account, or payment effect. The gate never reads `.env`,
contacts live discovery, selects a live runner, makes a model/application
request, reserves a live session, or mutates browser/account state.
