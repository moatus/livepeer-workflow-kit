# Decision 016 — Observed Public-Field Candidate Identity Binding

## Context

The first post-readiness live discovery returned two exact eligible
`single_shot` candidates but neither supplied every member of the kit's
invented `url + runner_id + orchestrator_id` tuple. The public SDK did return
enough stable route contract data to distinguish and price candidates. The
tuple was not an upstream SDK requirement, a payment requirement, or a roadmap
invariant; treating absent optional fields as an external blocker contradicted
the observed public surface and delayed the minimal product proof.

Decision 014 remains authoritative for native-denominated budgets, minimum-price
selection, fresh observation binding, and the M6 metered-lifecycle boundary.
Decision 017 amends the former uniqueness-only tie rule. This decision amends
only the candidate-identity mechanism.

## Standing Principles

For this integration and subsequent work:

1. distinguish kit-imposed constraints from upstream, roadmap, user, and
   irreversible external contracts;
2. replace a kit-invented blocker with the narrowest safety-preserving
   mechanism rather than presenting it as an upstream requirement;
3. prefer observed live behavior over speculative strictness;
4. escalate only spend, credential, external/irreversible mutation, or
   roadmap-abandonment decisions;
5. use the cheapest reversible probe that can answer the next question; and
6. prioritize working product proof over milestone-ladder ceremony.

Decision 015's severity gate, terminal verdicts, bounded iteration,
representative-test rule, tracer-bullet sequencing, and evidence economy remain
in force.

## Choice

Each eligible candidate receives one derived identity from the stable public
fields actually present. The canonical field order is:

```text
url
application
execution_mode
price.value
price.currency
price.unit
runner_id
orchestrator_url
```

`application`, normalized `execution_mode`, and exact typed price
value/currency/unit are required by the reviewed route contract. URL, runner
ID, and the SDK's public `orchestrator_url` identity are included when present;
they are not invented, awaited, or independently required.

The in-memory canonical encoding is UTF-8 JSON with no whitespace:

```text
[
  "livepeer.gateway_sdk.candidate_identity.v1",
  [[field_name, type_tag, verbatim_value], ...]
]
```

Fields follow the fixed order above. `type_tag` is `string` or `integer`, so an
integer public price and the same textual price do not collapse. The SHA-256 of
those bytes is `candidate_identity_hash`. Raw values, URLs, runner identities,
and orchestrator identities never leave memory. Persisted safe metadata is
limited to:

- `candidate_identity_schema`;
- the ordered `candidate_identity_field_set` names;
- `candidate_identity_hash`; and
- the already-approved route contract metadata: reviewed application,
  normalized mode, exact typed public price, availability, capture time, and
  candidate counts.

The `(schema, field set, hash)` contract must distinguish every eligible
candidate returned by that discovery. Duplicate derived identities fail closed
as `ambiguous_candidate_identity`. Per Decision 017, identity ordering may
choose only within the set of candidates sharing the exact numeric minimum.

Immediately before execution, newly returned candidates are filtered to the
same reviewed application and target mode, strictly price-projected, and
re-derived. Before provider construction at the shipped CLI boundary and
before any `call_runner` or payment-capable operation at the adapter boundary,
the deterministic minimum-price candidate must match the observation's exact
identity, identity field set/schema, application, normalized mode, exact typed
price, compatible candidate count, complete eligible candidate-set digest and
contract, tied-minimum membership/count, and selection policy. Candidate,
field-set, price, tied-set, or candidate-set churn fails closed.

Decision 018 may choose only the immediate next identity in that already-bound
tied-minimum order after a strict prior-attempt artifact and fresh official
account charge-clearance artifact validate. The complete Decision-016 identity
and candidate-set recomputation remains mandatory; no optional field is
invented and no candidate outside the tied-minimum set is admitted.

## Unchanged Safety And Spend Contract

- The M5 proof remains one minimal Roboflow-authored text-completion job.
- `--max-cost-usd 0.01` remains mandatory reporting-only metadata without
  authoritative conversion evidence.
- The user-supplied `--max-price-wei` remains the binding native ceiling; no
  exchange rate or discovered-price-derived ceiling is introduced.
- The proof CLI timeout is explicit, positive, and at most 5 seconds. Fixed
  work uses one unit; seconds work uses `ceil(timeout_seconds)`; both retain
  exact Decimal `1.012` authorization padding.
- Minimum-price selection, mixed-dimension refusal, malformed eligible-price
  refusal, zero product retries, `max_payment_challenge_retries=0`, no provider
  fallback, credential redaction, and the absolute one-completed-job cap are
  unchanged. Decision 018 permits at most one additional distinct-candidate
  attempt after charge clearance, never an individual-candidate retry.
- M6 is not started and Decision 014's metered reserved-lifecycle boundary is
  unchanged.

## Verification And Evidence Boundary

Permanent tests are representative: optional identity fields absent, stable
ordering/hash, duplicate identity refusal, typed price distinction, reversed
discovery order, field-set churn, candidate-set churn, minimum-price ties, and
mixed/malformed prices. Exhaustive field matrices are not added.

Per Decision 015, these internal invariants are test claims, not new
spend/network evidence. Historical discovery and blocked/readiness evidence is
not rewritten. This offline implementation reads no credentials, performs no
network activity, and authorizes no paid operation.

## Governing Text Amended

- Decision 014's identity paragraph (budget and M6 lifecycle choices remain)
- `../proposal/livepeer-agent-media-roadmap.md`
- `../proposal/livepeer-agent-media-product-overview.md`
- `../proposal/livepeer-agent-media-product-spec.md`
- `../proposal/livepeer-agent-media-gateway-sdk-integration-spec.md`
