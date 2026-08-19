# Decision 020 — SDK Parity And Agent Spend Autonomy

Amended by Decision 023: `--max-price-wei` is an optional Gateway spend
ceiling, not a prerequisite; absence means unlimited SDK execution.

## Context

The M5 canary accumulated kit-owned route identities, observations, freshness
windows, price ordering, attempt counts, and payment retry rules that the
official Gateway SDK does not require. Those rules rejected SDK-valid routes
and made an agent depend on proof-harness ceremony. Decisions 014 and 016–019
encoded parts of that behavior. This constitution supersedes every conflicting
product-facing contract in those decisions; their historical evidence remains
truthful and immutable.

The official SDK already owns discovery-order cursor iteration, runner calls,
payment challenges, signer refresh, and metered funding ticks. The product adds
only a command timeout and an exact cumulative native authorization ledger.
The dashboard-verified approximately-five-dollar allowance with no payment
method is an external account backstop, never an exchange-rate conversion.

## Choice

The one current production command is:

```text
python3.12 -m livepeer_roboflow run --workflow workflow.json \
  --input prompt='"Reply with OK."' \
  --input provider='"gateway_sdk"' \
  --provider gateway_sdk --max-price-wei 1000000000000000 \
  --timeout-seconds 5 --json
```

`--max-price-wei` is the exact command-wide native authorization budget. It is
required, parsed as a positive uint256 integer, and enforced immediately before
every SDK signer request. A single ledger is shared by every SDK payment tick
and every candidate visited during this command. Each tick reserves the exact
integer SDK `maxPrice`, computed as
`ceil(unit_price_wei * 1012 / 1000)` using integer/rational arithmetic; the tick
is rejected before contacting the signer when
it would make cumulative authorization exceed the declared budget. Every
authorization request is counted conservatively because SDK 1.0 exposes no
authorization-event identity. SDK metered ticks, payment-challenge retries,
signer refresh, and discovery-order candidate iteration otherwise retain SDK
behavior.

SDK 1.0 does not expose the actual runner-request count, payment-challenge
retry count, or configured/default retry maximum through its public result.
Public evidence reports those values as explicit `unknown`; it never infers a
retry count from other counters. The signer authorization attempt count and
per-tick records come directly from the command ledger and are reported as
known observable facts.

The timeout covers discovery and all candidate calls. The current executor is
the M5 bounded one-block text-completion canary, not arbitrary Roboflow
composition. General advertised-capability parity is the next ladder.

The CLI never describes a USD report as a cap. Actual USD is populated only
from an authenticated PymtHouse usage surface; this executor does not consume
one, so USD status is `unknown`. Native `authorized_wei` is the ledger total;
`paid_wei` remains unknown after signer activity unless the SDK supplies an
actual payment result. Authorization is not settlement.

## Gateway Parity Sweep

The table enumerates the reachable public CLI → finite workflow → adapter →
official SDK checks after this decision. “Removed” means no longer reachable on
product execution; diagnostic/historical evidence may retain a plainly labeled
record of the old fact.

| ID | Check or behavior | Classification | Decision 020 disposition |
|---|---|---|---|
| S01 | Resolve signer URL and headers | SDK-required | Keep; required by SDK signer construction. |
| S02 | Resolve discovery URL or orchestrator inputs | SDK-required | Keep; pass through SDK-native fields. |
| S03 | Select the requested application through `runner_selector(app=...)` | SDK-required | Keep once at the SDK selector. |
| S04 | Consume the SDK cursor candidate order | SDK-required | Keep without product reordering. |
| S05 | Require cursor entries to be SDK `LiveRunnerInstance` values | SDK-required | Keep at the public SDK result boundary. |
| S06 | Execute through public `call_runner` | SDK-required | Keep. |
| S07 | Parse 402 payment challenges | SDK-required | Delegate to SDK. |
| S08 | Map SDK price units to SDK payment types | SDK-required | Delegate to SDK; wrapper verifies the same mapping. |
| S09 | Parse signer payment and state responses | SDK-required | Delegate to SDK. |
| S10 | Payment-challenge and signer-refresh retry behavior | SDK-required | Use SDK defaults. |
| S11 | Require public `LiveRunnerCallResult` | SDK-required | Keep at SDK boundary. |
| S12 | Decode SDK runner response JSON | SDK-required | Delegate to SDK. |
| S13 | Prevent workflow options from overriding signer credentials | SDK-required | Keep as credential-boundary integrity. |
| S14 | Read SDK public exception class/status for a secret-free CLI failure | SDK-required | Keep; never project SDK message, body, URL, or headers. |
| B01 | Require `--max-price-wei` for gateway execution | budget-or-timeout | Keep as the declared enforceable budget. |
| B02 | Parse the budget as positive uint256 | budget-or-timeout | Keep with integer arithmetic. |
| B03 | Enforce the M5 command timeout | budget-or-timeout | Keep across discovery and execution. |
| B04 | Require priced paid candidates | budget-or-timeout | Skip candidates whose authorization cannot be bounded. |
| B05 | Require native `wei` currency for this ledger | budget-or-timeout | Skip non-native candidates; no conversion is invented. |
| B06 | Require an SDK-supported payment unit | budget-or-timeout | Skip candidates the signer mapping cannot bind. |
| B07 | Compute exact integer padded per-unit `maxPrice` | budget-or-timeout | Keep at signer-session construction. |
| B08 | Reserve every signer request as one authorization tick | budget-or-timeout | Keep immediately before signer I/O. |
| B09 | Share cumulative authorization across ticks and candidates | budget-or-timeout | Keep; reject only the over-budget tick. |
| B10 | Normalize either SDK or outer-deadline expiry to `command_timeout` | budget-or-timeout | Keep one stable timeout result; charge truth remains ledger-derived. |
| M01 | Workflow document must be a JSON object | malformed-data SDK-cannot-parse | Keep in shared validate/run parsing. |
| M02 | Workflow must map to the M5 one-block canary payload | malformed-data SDK-cannot-parse | Keep as the explicit executor scope. |
| M03 | Runtime input values must match declared input types | malformed-data SDK-cannot-parse | Keep in the shared validator. |
| M04 | Prompt must be a bounded string | malformed-data SDK-cannot-parse | Keep before SDK payload construction. |
| M05 | `max_tokens` and temperature must fit the reviewed app request schema | malformed-data SDK-cannot-parse | Keep before SDK payload construction. |
| M06 | SDK cursor must expose a candidate sequence | malformed-data SDK-cannot-parse | Keep at SDK result parsing. |
| M07 | Candidate price must be SDK-numeric and finite | malformed-data SDK-cannot-parse | Keep; accept SDK-valid int, string, or float shapes. |
| M08 | Successful text response must match the canary result schema | malformed-data SDK-cannot-parse | Keep; otherwise no completed text can be returned. |
| I01 | Candidate public-field identity hash | kit-invented | Removed from execution. |
| I02 | Eligible-candidate set digest | kit-invented | Removed from execution. |
| I03 | Route-observation freshness window | kit-invented | Removed from execution. |
| I04 | Route-observation prerequisite | kit-invented | Removed from execution. |
| I05 | Second exact-application equality check | kit-invented | Removed; SDK selector owns app filtering. |
| I06 | Profile/discovery execution-mode equality | kit-invented | Removed. |
| I07 | One common price dimension across candidates | kit-invented | Removed; candidates bind independently. |
| I08 | Unique-cheapest requirement | kit-invented | Removed. |
| I09 | Product cheapest-first/hash ordering | kit-invented | Removed; SDK discovery order is used. |
| I10 | Three-candidate maximum | kit-invented | Removed. |
| I11 | Product-derived distinct-candidate identity requirement | kit-invented | Removed. |
| I12 | Unsigned pre-payment probe | kit-invented | Removed. |
| I13 | Advance only after a proven pre-payment rejection | kit-invented | Removed; mirror SDK cursor continuation. |
| I14 | Terminal iteration after signer activity | kit-invented | Removed; ledger remains shared. |
| I15 | One authorization/payment sequence per command | kit-invented | Removed; metered ticks are normal. |
| I16 | Zero additional payment-challenge retries | kit-invented | Removed; SDK default applies. |
| I17 | Zero signer-refresh retries | kit-invented | Removed; SDK default applies. |
| I18 | No repeated/fourth candidate metadata contract | kit-invented | Removed. |
| I19 | Prior-attempt handoff artifact | kit-invented | Removed from execution. |
| I20 | Charge-clearance handoff artifact | kit-invented | Removed from execution. |
| I21 | Reporting-only USD command value | kit-invented | Removed from current CLI. |
| I22 | Budget derived from the cheapest candidate | kit-invented | Removed; agent declares the ledger budget. |
| I23 | Fixed/seconds-only product price gate | kit-invented | Removed; all SDK payment units may bind. |
| I24 | Session-ID/result-shape payment heuristic | kit-invented | Removed; signer boundary is authoritative. |
| I25 | Exception-shape `runner_timeout_charge_unknown` translation | kit-invented | Removed; timeout and signer evidence are independent. |

Classification counts: **14 SDK-required, 10 budget-or-timeout, 8
malformed-data SDK-cannot-parse, and 25 kit-invented (57 total).**

## Permanent Review Contract

`docs/review-contract.md` is the permanent review contract. Every future review
prompt must include its contract paragraph verbatim. Findings caused solely by
a stricter kit rule are resolved by deleting that rule.

## Consequences

- Agents choose one enforceable native budget and can run without a human
  approval handoff.
- Multiple SDK metered ticks and candidate attempts are normal while the shared
  ledger has room.
- Evidence records per-tick and cumulative authorization without claiming paid
  settlement or USD actual.
- Read-only doctor artifacts remain historical/diagnostic and are not product
  inputs.
- Validation and execution retain one literal shared validation path.
- The no-payment-method account allowance remains an external backstop fact.

## Governing Text Amended

- Decisions 014 and 016–019, wherever their product-facing contracts conflict
- `../README.md`
- `../docs/operations/finite-text-completion-workflow.md`
- `../docs/operations/gateway-sdk-m5-paid-workflow-proof.md`
- `../skills/livepeer-workflow-construction/` and its packaged copy
- `../AGENTS.md` and `../CLAUDE.md`

## Verification

Offline representative probes cover multiple metered ticks, exact-bound
success, next-tick-over-bound rejection before signer I/O, multiple candidates
sharing one ledger, SDK-valid candidate shapes, malformed data, honest cost,
safe dotenv behavior, documented commands, clean built installs, and packaged
`.env.example`. Network-denied tests use synthetic configuration only; no live
or paid operation is part of this decision pass.
