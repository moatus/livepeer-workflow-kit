# Gateway SDK M5 Historical Offline Readiness Correction

This document preserves the former two-step M5 proof procedure as historical
evidence only. It is not a current execution guide. Decision 020's command is
documented in `finite-text-completion-workflow.md`. The doctor artifact remains
an optional diagnostic/harness output, not an execution prerequisite.

M5 is the minimal paid Roboflow-authored `text.completion` rung. It is not a
composed-media or media-parity milestone. This correction was implemented and
validated offline with `paid_application_jobs=0`; paid authorization remains
suspended. The first blocked preflight files remain immutable historical
evidence.

## Superseded two-step CLI surface

The former procedure first used shipped read-only doctor
to produce the sanitized route artifact:

```text
livepeer-roboflow doctor --provider gateway_sdk --network-discovery \
  --gateway-application <REVIEWED_APPLICATION> \
  --gateway-route-observation-output <ROUTE_JSON> --json
```

That command records one logical SDK discovery invocation. The SDK may fan out
protocol HTTP internally; the product does not claim an HTTP request count.
Doctor does not call `cursor.next`, `call_runner`, an application, or payment.

It then required a separately confirmed native ceiling:

```text
livepeer-roboflow run --workflow <WORKFLOW_JSON> \
  --input prompt=<TYPED_JSON_STRING> --input provider='"gateway_sdk"' \
  --provider gateway_sdk --max-cost-usd 0.01 \
  --max-price-wei <USER_CONFIRMED_POSITIVE_INTEGER> \
  --timeout-seconds <EXPLICIT_DECIMAL_IN_0_TO_30> \
  --gateway-route-observation <ROUTE_JSON> --json
```

`--max-cost-usd 0.01` is mandatory reporting policy. It is not converted to
wei and is not claimed to numerically constrain a wei authorization.
`--max-price-wei` is the binding user-supplied uint256 ceiling. The discovered
price never supplies that ceiling. No ETH/USD rate is introduced or assumed.

These requirements are historical. Decision 019 makes `--max-price-wei` an
optional override, defaults the timeout to five seconds, and removes
`--gateway-route-observation` from the run surface.

The former procedure used a superseded price derivation and artifact-binding
rules; neither is a current product contract. The active exact integer formula
and one-command boundary are documented in Decision 019 and the paid workflow
guide.

## Evidence truth

The readiness evidence distinguishes:

- functional SDK payment: proof that the public SDK traversed its payment
  exchange for the application result; from this offline correction, none;
- Decision 013 verification: cryptographic or independently authenticated
  settlement proof; from this offline correction, false; and
- historical read-only discovery: one logical invocation from the first
  blocked attempt, while HTTP fanout was neither retained nor attested.

The offline readiness gate scrubs credential-shaped environment variables,
sets `PIP_NO_INDEX=1`, blocks non-loopback DNS/connects for suites, rebuilds the
kit wheel/plugin, locally builds and installs stock Roboflow outside every
checkout, compiles the golden, and runs the shipped recorded-local CLI with
all socket and DNS functions disabled. It cannot execute the paid path.
