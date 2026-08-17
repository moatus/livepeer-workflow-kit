# Gateway SDK one-command paid authored-workflow proof

Decision 020 supersedes the historical artifact-handoff procedure below. This
executor is the M5 bounded one-block text-completion canary, not arbitrary
Roboflow composition. Install the default Python 3.12 wheel (which declares
stock Inference, the official SDK, and dotenv), copy `.env.example` to `.env`,
and put `LIVEPEER_GATEWAY_TOKEN` there. Explicit environment values win. The
current public product command is:

```bash
python3.12 -m livepeer_roboflow run --workflow workflow.json \
  --input prompt='"Reply with OK."' \
  --input provider='"gateway_sdk"' \
  --provider gateway_sdk --max-price-wei 1000000000000000 \
  --timeout-seconds 5 --json
```

The required `--max-price-wei` value is the command-wide native authorization
budget. One exact ledger spans every SDK signer request and every candidate.
The next over-budget tick is rejected before signer I/O; SDK cursor order,
payment challenges, refresh, and metered ticks otherwise retain SDK behavior.
Route observations, identities, prior-attempt handoffs, and charge-clearance
documents are not product inputs. The result cost object reports cumulative
authorization without inferring settlement and leaves USD actual unknown
without authenticated PymtHouse usage.

## Historical M5 record

M5 is limited to one previously authorized paid application job through the
packaged `livepeer.cli.v1` finite-workflow surface. It does not admit media,
vision, a second application job, a retry after ambiguity, provider fallback,
M6 work, wallet/account mutation, publication, or runner deployment.

## 2026-08-16 preflight result

The credential-free M4 gate passed before `.env` was read. Its source manifest,
wheel, plugin, golden workflow, and M0-M4 evidence hashes were independently
recomputed. A clean installation of that wheel built and validated the shipped
one-block workflow with its one-operation, one-token, non-streaming bounds.

Credentials were then loaded once in a tracing-disabled subprocess. The
packaged `capabilities` and `search` commands confirmed the statically reviewed
task/block contract. One exact-application `doctor --network-discovery` call
used the official SDK and returned two priced single-shot candidates. Doctor
reported `application_request_performed=false`, `paid_side_effect=false`, and
`selection_performed=false`.

Execution stopped at preflight. The shipped safe doctor output provides only
`price_present`; it omits each candidate's price value, currency, unit,
observation timestamp binding, and identity hash. Therefore the cheapest exact
candidate cannot be selected or bound, and the SDK's Decimal `1.012`
authorization padding cannot be proven within the CLI's USD 0.01 ceiling. The
production workflow command also remains intentionally fail-closed without the
M3 fresh exact-route observation.

No application job, payment exchange, model request, media/vision call, or
retry occurred. Payment evidence is `none`, cost observed is zero, and Decision
013 remains unverified.

## Offline validation

The captured blocker is validated without SDK/provider imports, subprocesses,
or network access:

```bash
python3 gates/gateway-sdk-primary/run_m5.py --json
python3 -m pytest -q tests/test_gateway_sdk_m5.py
```

The offline gate validates the one-job authorization boundary, one read-only
discovery call, zero application jobs, missing/unproven price and candidate
binding, recursive secret scan, source hashes, and truthful Decision 013 state.
It has no execution mode and cannot issue or retry a paid operation.

At that historical point, the proposed next action was a separately reviewed
route-observation change followed by new paid authorization. That authorization
was not consumed by an application job and did not carry forward.

## Superseded Decision 018 failover boundary

The later first application attempt reached `call_runner`, completed zero
durable operations, and failed with `LivepeerHTTPError`. Its status code was not
historically retained and its charge state is unresolved. That evidence is
immutable; a separate strict prior-attempt handoff binds it without inventing a
status.

This section records the former proof-harness rule and is not an active product
procedure. Under Decision 018, no subsequent gateway workflow was executable
until a fresh official account
usage check produces
`livepeer.gateway_sdk.account_charge_clearance.v1` with app-matched M2M or
authorized provider-session access and explicit
`unresolved_charge=false`, `charge_observed=false`, and
`settlement_observed=false`. The current inconclusive charge-check artifact is
never accepted. The failover CLI additionally requires:

```text
--gateway-prior-attempt <prior-attempt.json>
--gateway-charge-clearance <charge-clearance.json>
```

After every prior route/workflow/price/budget field rebinds, Decision 018 could
select only the immediate next distinct identity in the unchanged tied-minimum
order. It never retries the first identity, never selects outside the minimum
set, never ran a third candidate, and permitted at most one completed paid job.
Decision 019 retired these product-facing flags and artifacts while preserving
the historical evidence unchanged.
