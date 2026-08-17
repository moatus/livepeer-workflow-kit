# Decision 014 — Native Gateway Budget And Metered Lifecycle Boundary

## Context

Gateway discovery reports prices in a native dimension such as
`wei/seconds` or `wei/fixed`. The public product flag `--max-cost-usd` is a USD
reporting ceiling. Comparing either a discovered wei value or an SDK-padded
wei authorization directly to `0.01` USD is dimensionally invalid. Deriving a
native authorization ceiling from the discovered price also fails to express
the user's maximum authorization and lets route metadata choose its own cap.

SDK 1.x additionally exposes metered payment/session pieces without one public
primitive that atomically binds an exact selected candidate, a maximum native
authorization, zero additional challenge retries, and session-owned ongoing
funding. M5 needs only a single-shot text-completion job; composed media and
metered reserved lifecycle work remains M6.

## Choice

Gateway SDK production execution requires both ceilings:

- `--max-cost-usd 0.01` remains the mandatory human/product reporting ceiling
  for the M5 proof; and
- `--max-price-wei POSITIVE_INTEGER` is a mandatory, binding, user-supplied
  native authorization ceiling.

No ETH/USD exchange rate is introduced, fetched, inferred, or assumed. In the
absence of explicit authoritative conversion evidence, the kit reports that
the USD ceiling is not numerically enforceable against wei. A USD-only request
fails closed. The user must review discovery pricing and explicitly confirm
the native wei ceiling before the one M5 application job is authorized.

The preflight calculation is:

```text
fixed pricing:          worst_case_units = 1
seconds/live metering:  worst_case_units = ceil(explicit timeout_seconds)
required native ceiling: ceil(unit_price_wei * worst_case_units * 1012 / 1000)
required:                required native ceiling <= --max-price-wei
```

The timeout is mandatory for the M5 production CLI, greater than zero, no
greater than 5 seconds, and has no hidden minimum. The broader typed profile's
30-second ceiling is not the paid-proof bound. Boolean, float, zero,
negative, malformed, fractional, over-precision, or uint256-overflow native
ceilings are rejected. Unsupported or mixed currencies/units, missing fields,
and price/candidate mismatches fail closed.

As amended by Decisions 016 and 017, read-only discovery derives one domain-separated
candidate identity from the stable public fields actually present; it does not
require the kit-invented URL/runner/orchestrator tuple. Raw values and SDK
objects remain in memory. Only the derived hash, its safe ordered field-set
contract, and approved route metadata are persisted. Derived identities must
distinguish every eligible candidate. After complete strict projection and
dimension comparability, selection uses the numeric minimum price; equal
minimum-price candidates are resolved by the lexicographically smallest
identity hash within that minimum set only. The complete eligible candidate-set
contract/digest, tied-minimum membership/count, policy, selected identity,
application/mode, exact typed price, and compatible candidate count must match
execution rediscovery before any budget or application/payment operation.

The one-shot M5 request retains zero product retries,
`max_payment_challenge_retries=0`, and no provider fallback. Decision 018
permits only one distinct-candidate failover inside an unchanged bound
tied-minimum set after strict official account charge clearance proves the
prior candidate attempt uncharged and incomplete. It never retries a candidate
and permits at most one completed paid job. A functional SDK
payment remains distinct from Decision 013 cryptographic or independently
authenticated settlement proof.

For metered reserved sessions, M6 must either obtain an upstream public
primitive that owns this complete binding/lifecycle or implement and gate the
product-owned composition with explicit funding, cancellation, cleanup,
charge-ambiguity, and exact-candidate tests. M5 does not implement or exercise
that lifecycle.

## Consequences And Verification

- The original one-completed-job cap and `$0.01` reporting ceiling are not
  weakened; Decision 018 permits at most two distinct tied-minimum candidate
  attempts and only after charge clearance.
- A discovered price never becomes the user's authorization ceiling.
- A clean installed CLI invocation must include an exact fresh route artifact,
  `--max-cost-usd 0.01`, `--max-price-wei`, and `--timeout-seconds`.
- Offline tests cover mixed dimensions, deterministic minimum ties, churn, hostile candidates,
  exact rational padding, fixed/seconds worst-case units, malformed native ceilings,
  and zero selection/application/payment during read-only discovery.
- The historical blocked M5 preflight remains immutable. Readiness evidence is
  a separate zero-job artifact.

## Governing Text Amended

- `../proposal/livepeer-agent-media-roadmap.md`
- `../proposal/livepeer-agent-media-product-overview.md`
- `../proposal/livepeer-agent-media-product-spec.md`
- `../proposal/livepeer-agent-media-gateway-sdk-integration-spec.md`
