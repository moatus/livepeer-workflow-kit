# Decision 019 — One-Command Gateway Execution And Bounded Candidate Iteration

## Context

The M5 tracer reached the real SDK data plane, but the product path accumulated
proof-harness ceremony: a separate doctor route artifact, a 300-second
freshness window, price-sensitive identity and set digests, a separately
confirmed native ceiling, prior-attempt and account-clearance handoffs, and a
terminal candidate-attempt rule. Those mechanisms were introduced by this kit;
they are not requirements of Roboflow, the public Gateway SDK, the account, or
the product objective. They also contradict the intended agent experience: an
agent authors a portable Roboflow workflow and runs it on Livepeer in one
command.

The public SDK returns an in-memory candidate cursor specifically for bounded
candidate iteration. The provider dashboard has independently verified a
Starter allowance of approximately five dollars, no payment method, and a
remaining hard account backstop. Decision 015 therefore requires the product
to keep the spend invariants and remove the ceremony rather than preserve the
ceremony as product behavior.

This decision supersedes the product-facing route-artifact, identity-rebinding,
set-digest, charge-clearance, and one-attempt portions of Decisions 014 and
016–018. Their historical evidence remains truthful and immutable. Decision
014's exact native arithmetic and M6 reserved-metered lifecycle boundary remain
authoritative.

## Choice

The standard production surface is:

```text
livepeer-roboflow run --workflow WORKFLOW.json \
  --provider gateway_sdk --reporting-cost-usd 0.01
```

The command validates the portable workflow through installed stock Roboflow,
constructs the configured Gateway SDK provider, performs exactly one discovery,
strictly projects all exact-application `single_shot` candidates, orders them
by exact numeric price and then deterministic derived identity, performs native
budget preflight, and executes within the same in-memory session. It does not
require or consume a doctor route file, freshness artifact, prior-attempt
handoff, charge-clearance document, or identity/set digest.

`--timeout-seconds` remains an optional `(0, 5]` override and defaults to five
seconds. `--max-price-wei` remains an optional exact positive uint256 override.
The one spend derivation is exactly:

```text
padded_per_unit_wei = ceil(unit_price_wei * 1012 / 1000)
units = 1                                      # fixed
units = ceil(timeout_seconds)                  # wei/seconds
preflight_worst_case_wei = padded_per_unit_wei * units
```

where fixed pricing uses one unit and seconds pricing uses
`ceil(timeout_seconds)`. The bound is computed with integer arithmetic and must
fit uint256. It is fixed for the command: a later candidate whose padded worst
case exceeds it is not attempted. An explicit override is a tighter bound, so
the effective command ceiling is the lesser of the derived bound and the
override. Malformed, fractional-wei, mixed-dimension, unsupported, overflowed,
or otherwise unbounded pricing fails closed.

`--reporting-cost-usd 0.01` is reporting-only and is never described or used as
a ceiling. `gateway_sdk` rejects the former `--max-cost-usd` syntax. No ETH/USD
conversion is invented. USD actual remains unknown unless obtained from an
authenticated PymtHouse usage result, including its source/status. The
dashboard-observed approximately-five-dollar included allowance and absence of
a payment method are an account backstop fact, not a conversion.

## Candidate Iteration And Payment Boundary

Single-shot execution considers at most three distinct candidates from the one
discovered in-memory set. Candidates are cheapest-first; equal prices use the
existing deterministic public-field-derived hash order. No candidate is
attempted twice and no fourth candidate is reachable. This is normal
within-provider candidate iteration, not provider fallback.

To make `payment_observed=false` structural rather than inferred from a failed
paid call, each candidate is first called without signer material:

- a successful response completes the command without payment;
- a non-402 runner-side rejection is recorded as uncharged and permits the
  next candidate;
- a 402 proves that no payment has yet occurred and permits exactly one signed
  call to that candidate; and
- a timeout or any failure after entering the signed call is terminal and
  charge-ambiguous. No next candidate is attempted.

Every SDK call sets `max_payment_challenge_retries=0`. At the official SDK
signer boundary, a product-owned `LivePaymentSession` wrapper replaces SDK
1.0's float-expanded `maxPrice` with the exact padded integer per-unit ceiling,
disables signer refresh retries, and permits at most one signer/payment
sequence for the whole command. Boundary entry is shared by the complete
candidate loop, not reset per candidate. A signer authorization attempt sets
`payment_observed=true` before awaiting the signer, so success remains truthful
when the SDK discards `payment_session` and public session IDs are equal; a
failure after signer-boundary entry is terminal and charge-unknown.

For both price modes, the signer wrapper supplies exactly
`padded_per_unit_wei` as integer `maxPrice`. For seconds pricing, the command
timeout bounds the duration of SDK-owned upfront and ongoing funding and the
preflight total is exactly `padded_per_unit_wei * ceil(timeout_seconds)`.
Preflight checks that total against the internally derived bound and optional
tighter `--max-price-wei` before signer/payment. Evidence records exactly
`total_bound_enforcement=preflight_and_timeout` and
`signer_bound_enforcement=per_unit`; the signer does not claim to enforce a
command total. There is no cross-provider fallback, concurrent
candidate, application-level retry, second signer/payment sequence, or more
than one completed result.

Public and durable provider metadata records each candidate ordinal, safe
derived identity hash, exact public price, `padded_per_unit_wei`,
`preflight_worst_case_wei`, command-native
bound, outcome, public exception class, validated HTTP status when available,
payment observation, and charge ambiguity. It never records URLs, response
bodies, headers, credentials, SDK objects, payment material, or raw upstream
messages.

## Product And Harness Boundary

The following are retired from the standard product execution surface:

- `--gateway-route-observation`;
- `--gateway-prior-attempt`;
- `--gateway-charge-clearance`;
- required `--max-price-wei`; and
- required `--timeout-seconds`.

The old Gateway `--max-cost-usd` syntax is also retired. It remains available
only for providers whose product path actually enforces it (including the
explicit zero-cost recorded runner); Gateway use fails with a migration error.

Read-only `doctor --network-discovery` and its sanitized optional output remain
diagnostic and proof-harness tools; they are not an execution prerequisite.
Historical M5 evidence and its old schemas remain records of what happened,
not active authorization contracts. Obsolete Decision-018 product failover code
and tests are deleted rather than retained as a parallel compatibility layer.

## Verification

One correction pass adds representative offline tests through the real
adapter-to-official-SDK boundary proving:

- first, second, or third candidate success stops exactly once;
- three rejections are terminal, no candidate repeats, and no fourth candidate
  is attempted;
- a paid or charge-ambiguous failure stops the loop;
- the default command-native bound cannot expand for a later candidate;
- an explicit native override is enforced by command preflight (and, for fixed
  pricing, by the identical signer ceiling);
- a large fixed price never authorizes above the exact integer ceiling and one
  wei below fails before signer/application work;
- metered per-unit signer authorization is exact while preflight plus timeout
  bounds the worst-case command total;
- signer-boundary activity, rather than result-shape inference, controls
  payment evidence and candidate termination;
- every call uses zero payment-challenge retries and provider fallback remains
  false; and
- the public parser accepts the standalone command without artifact flags.

One independent spend review asks only whether the loop can exceed the command
budget or double-pay. After acceptance, one fresh blind clean-installed agent
authors the workflow from public documentation and runs the one live command.
M6 does not start without discussion.

## Governing Text Amended

- Decision 014's product-facing native-confirmation and route-artifact rules
- Decisions 016–018's product-facing identity/set/failover handoffs
- `../proposal/livepeer-agent-media-roadmap.md`
- `../proposal/livepeer-agent-media-product-overview.md`
- `../proposal/livepeer-agent-media-product-spec.md`
- `../proposal/livepeer-agent-media-gateway-sdk-integration-spec.md`
