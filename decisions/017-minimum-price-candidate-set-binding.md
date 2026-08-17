# Decision 017 — Minimum-Price Candidate-Set Binding

## Context

The sole post-Decision-016 discovery returned two distinct, strictly projected
candidate identities for the reviewed application and `single_shot` mode. Both
used the same `wei/seconds` dimension and the same numeric minimum price. The
Decision-016 rule that required the minimum to be unique was invented by this
kit rather than required by the SDK, payment protocol, roadmap, or user spend
contract. Rejecting an otherwise comparable minimum-price set blocked the M5
tracer bullet without reducing authorized spend.

Decisions 014–016 remain authoritative for native budgeting, public-field
identity, freshness, credential safety, and the M6 lifecycle boundary. This
decision amends only minimum-price tie selection and the observation binding
needed to keep that selection stable through execution rediscovery.

## Choice

Every exact-application, target-mode candidate is strictly projected before a
minimum is computed. Derived identities must be distinct; application, mode,
currency, and unit must be comparable; and every exact typed price value must
be valid. Duplicate identities, malformed eligible candidates, absent price,
or mixed price dimensions fail closed before selection.

The selection policy is
`livepeer.gateway_sdk.minimum_price_identity_hash.v1`:

1. compute the exact numeric minimum across the complete eligible set;
2. form the set of candidates whose numeric price equals that minimum; and
3. select the lexicographically smallest Decision-016 candidate identity hash
   within that tied-minimum set.

A single minimum retains the same result as before. Identity ordering is never
considered outside the equal minimum-price set and therefore cannot select a
higher-priced candidate.

The sanitized observation persists a domain-separated candidate-set binding
under `livepeer.gateway_sdk.eligible_candidate_set.v1`. Its canonical contract
is sorted by identity hash and contains, for every eligible candidate, only:

- candidate identity hash, identity schema, and ordered identity field set;
- exact typed public price value; and
- public price currency and unit.

The SHA-256 digest is computed over compact UTF-8 JSON of
`[candidate_set_schema, sorted_contract]`. The observation also persists the
sorted tied-minimum identity hashes, tied-minimum count, selection policy
version, and selected identity hash. Raw URLs, runner/orchestrator identities,
credentials, and SDK objects remain in memory and are never part of this
contract.

Before provider construction, the shipped CLI validates the complete persisted
contract, digest, policy, minimum membership, selected identity, selected typed
price, application/mode, freshness, and candidate count. During execution
rediscovery, the adapter reprojects the complete eligible set and requires
exact equality of the candidate-set contract/digest, tied-minimum membership
and count, selected identity, price dimension/value, application/mode, policy,
and compatible count before native budget preflight, `call_runner`, signer, or
payment activity. Candidate addition, removal, replacement, identity/field-set
churn, price churn, policy mismatch, or selection outside the minimum set fails
closed.

## Unchanged Safety And Spend Contract

- `--max-cost-usd 0.01` remains reporting-only without authoritative
  conversion evidence.
- The exact user-rule `--max-price-wei` remains the binding native ceiling.
- The M5 timeout remains explicit and in `(0, 5]`; fixed work uses one unit and
  seconds work uses `ceil(timeout_seconds)` and the native requirement is the
  exact integer `ceil(unit_price_wei * worst_case_units * 1012 / 1000)`.
- Budget overflow, stale observation, unsupported dimensions, credential
  exposure, product retries, SDK additional challenge retries, provider
  fallback, and more than one completed application job remain prohibited.
  Decision 018 permits one immediate-next distinct-candidate attempt inside the
  unchanged tied-minimum set only after strict official account charge
  clearance; an individual candidate is never retried.
- The sole M5 application authorization remains unused and
  `paid_application_jobs=0`. M6 is not started.

## Verification And Evidence Boundary

Representative permanent tests cover stable equal-minimum selection across
input order, exclusion of a lower-identity higher-price candidate, duplicate
identity refusal, tied-set/candidate-set churn before `call_runner`, and the
unchanged single-minimum/budget paths. Per Decision 015 these offline
invariants are test claims, not external-activity evidence. Historical M5
discovery and failure artifacts remain immutable.

## Governing Text Amended

- Decision 014's route-selection paragraph
- Decision 016's tie and execution-binding paragraphs
- `../proposal/livepeer-agent-media-roadmap.md`
- `../proposal/livepeer-agent-media-product-overview.md`
- `../proposal/livepeer-agent-media-product-spec.md`
- `../proposal/livepeer-agent-media-gateway-sdk-integration-spec.md`
