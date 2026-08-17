# Decision 018 — Tied-Minimum Candidate Failover After Charge Clearance

## Context

The first M5 application attempt used the deterministic first identity in the
Decision-017 tied-minimum set. Execution rediscovery and native budget
preflight passed, `call_runner` was invoked once, and the public SDK raised
`LivepeerHTTPError`. The durable run completed zero operations and retained no
functional payment observation, but the historical CLI path did not retain a
safe HTTP status and the account charge state remains inconclusive.

Decisions 014, 016, and 017 correctly bind native spend, public candidate
identity, the complete eligible candidate set, and deterministic minimum-price
selection. Their prohibition on every second candidate attempt was a
kit-imposed liveness rule, not an SDK, roadmap, or user spend requirement. A
narrow failover within the already-bound equal-price set is safe only after the
first attempt is proven uncharged and incomplete.

## Choice

For this single-shot M5 proof, exactly one failover attempt may target the
immediate next distinct candidate in lexicographic identity-hash order within
the already-bound exact minimum-price set. The first candidate is never
retried. Each candidate is attempted at most once, there are at most two
candidate attempts total, and there is at most one completed paid application
job total. A second rejection is terminal: there is no third attempt, provider
fallback, or candidate outside the tied-minimum set.

The failover is executable only when two strict sanitized artifacts validate:

1. `livepeer.gateway_sdk.prior_single_shot_attempt.v1` binds the immutable
   prior failure evidence, attempt window, attempted candidate identity,
   candidate-set digest, tied-minimum membership/order, exact typed price,
   route/workflow hashes, USD/native ceilings, timeout, failure stage/class,
   `payment_observed=false`, completed-operation count zero, and attempt count
   one.
2. `livepeer.gateway_sdk.account_charge_clearance.v1` binds that exact prior
   artifact, source evidence, and window; proves an official PymtHouse usage
   query used app-matched M2M authorization or an authorized provider session;
   and states `unresolved_charge=false`, `charge_observed=false`, and
   `settlement_observed=false`. The clearance is valid for at most 300 seconds
   with 30 seconds future skew. Missing, unknown, stale, mismatched,
   inconclusive, or secret-unsafe clearance fails before provider construction.

Execution rediscovery must reproduce the reviewed application and
`single_shot` mode, complete eligible-candidate contract/digest, tied-minimum
membership/order/count, compatible count, exact typed price/dimension, and the
Decision-017 base selection. The execution target must be exactly the immediate
next tied identity. Candidate addition, removal, replacement, price/field-set
churn, ceiling/timeout/workflow mismatch, or policy mismatch fails before
budget, `call_runner`, signer, or payment work.

`--max-cost-usd 0.01` remains reporting-only without authoritative conversion.
The prior exact user-rule `--max-price-wei`, timeout in `(0, 5]`, and exact
integer `ceil(price_wei * worst_case_units * 1012 / 1000)` authorization remain
unchanged. Product retries are zero,
`max_payment_challenge_retries=0`, provider fallback is false, and M6 remains
out of scope.

## Sanitized Runner Failure Contract

Future public CLI and durable failure output use
`livepeer.gateway_sdk.execution_failure.v1`. It contains only a stable failure
code, closed runner category/stage, a closed safe exception class, nullable
validated integer HTTP status, retry/charge booleans, zero completed-operation
count, selected candidate identity hash, candidate-attempt ordinal, and the
unchanged retry/fallback bounds.

When the public SDK exposes `LivepeerHTTPError.status_code`, the integer is
retained if it is in `100..599`. URL, headers, response body/text, request data,
SDK objects, inner exception strings, credentials, receipts, and payment
identities are never inspected for output or persisted. The historical failure
is supplemented honestly with `http_status=null` and
`status_not_retained_historically`; no status is invented.

## Consequences And Verification

- The current inconclusive charge-check artifact can never authorize failover.
- The public M5 CLI requires both `--gateway-prior-attempt` and
  `--gateway-charge-clearance`; absent clearance stops before provider
  construction.
- Representative tests cover immediate-next selection, no first-candidate
  retry, terminal second rejection, no out-of-set/higher-price selection,
  clearance and binding failures, and hostile HTTP material redaction.
- Recorded-local behavior and the exact native ceiling helper are unchanged.
- Historical live evidence remains byte-for-byte immutable. The separate
  historical handoff supplement binds it by SHA-256.
- Per Decision 015, offline invariants are test claims rather than new
  external-activity evidence.

## Governing Text Amended

- Decision 014's one-shot and route-binding consequences
- Decision 016's execution-binding paragraph
- Decision 017's unchanged one-attempt statement
- `../proposal/livepeer-agent-media-roadmap.md`
- `../proposal/livepeer-agent-media-product-overview.md`
- `../proposal/livepeer-agent-media-product-spec.md`
- `../proposal/livepeer-agent-media-gateway-sdk-integration-spec.md`
