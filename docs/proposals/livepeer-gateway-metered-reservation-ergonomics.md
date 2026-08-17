# Non-Published SDK Proposal: Exact-Candidate Metered Reservation

Status: prepared locally for maintainer review; not filed, published, or sent
upstream. Historical and superseded by Decision 020: the current product uses
official SDK retry/refresh defaults and does not request a zero-retry override.

## Problem

`livepeer-gateway` 1.0 exposes the ingredients for metered funding, but not one
operation that preserves all product invariants at once. The Workflow Kit has
already selected a public `LiveRunnerInstance`, must cap the SDK's additional
payment-challenge retries at zero, and needs the returned `LiveRunnerSession`
to own ongoing funding until `await session.aclose()`.

The public `reserve_session()` performs a new selection and does not accept an
exact candidate or a product-selected challenge limit. Calling public
`call_runner(runner=selected, ...)` can return
a public `LiveRunnerCallResult.payment_session`. That `LivePaymentSession`
offers public `get_payment()`, `send_payment()`, and `run_payments()` methods,
but SDK 1.0 has no public method that transfers it to the newly constructed
`LiveRunnerSession`. The existing attachment hook is private and is not an
acceptable product dependency.

## Preferred SDK Primitive

Add an exported operation with semantics equivalent to:

```python
await reserve_runner_session(
    runner=selected_runner,
    payload={},
    signer_url=signer_url,
    signer_headers=signer_headers,
    timeout=timeout,
) -> LiveRunnerSession
```

The SDK would perform the fixed or metered 402 exchange for that exact runner,
validate `session_id`, `app_url`, and `control_url`, attach any metered funding
to the session, and make `aclose()` the single public terminal owner. The
operation should document whether cancellation before return can leave a paid
reservation and how callers observe that ambiguous state.

An alternative patch is a public `LiveRunnerSession.from_call_result(...)`
factory or `attach_payment_session(...)` method. It must define idempotency,
task ownership, cancellation, and exact-once shutdown; simply exposing the
current private method under a new name is insufficient without that contract.

## Public-API Product Composition Alternative

Without an SDK addition, M6 could compose only exported pieces:

1. call the exact `LiveRunnerInstance` with public `call_runner` and zero
   additional challenge retries;
2. construct the exported `LiveRunnerSession` from validated public result
   data;
3. start and retain a product-owned task for public
   `LivePaymentSession.run_payments()` when `payment_session` is non-null;
4. cancel and await that funding task on every terminal path; and
5. await `session.aclose()` exactly once, defining precedence when funding and
   remote cleanup both fail.

This is technically possible without private fields, but it creates a new
product-owned lifecycle that needs dedicated timeout, cancellation, payment
failure, cleanup-precedence, and charge-ambiguity tests. M2 does not implement
or approve that policy.

Another alternative is to call public `reserve_session()` and accept its
selection/funding ownership. That is incompatible with the product's exact
candidate preflight and zero-additional-challenge contract, so it remains
rejected.

## Milestone Boundary

M2 continues to fail closed with
`sdk_reserved_metered_primitive_unavailable`. No Decision 014 is created here.
Before M6, Decision 014 is required only if product-owned metered funding is
deferred in favor of waiting for an upstream ergonomic primitive. Implementing
the public-API composition in M6 instead requires its full lifecycle tests and
governing contract updates, not an M2 shortcut.
