# Decision 025 — Explicit Unpriced Gateway Spend Override

## Context

Some otherwise usable Gateway applications do not advertise `price_info`.
When a caller supplies `--max-price-wei`, the SDK cannot compare those runners
to the requested ceiling and excludes or rejects them. Omitting the ceiling
already permits unlimited execution, but callers need an explicit way to keep
the shared ceiling for priced attempts while accepting an unpriced attempt.

## Decision

Add the launch-time option `--allow-unpriced-gateway-spend`. It belongs to the
runtime invocation, never to workflow JSON or an individual block.

The default remains fail-closed. With both `--max-price-wei` and the override,
the kit does not pass the numeric maximum as an SDK runner-selection filter.
It keeps one shared payment authorizer for the command:

- payment attempts that expose a positive wei amount still consume and obey
  the command-wide ceiling;
- payment attempts without a usable amount are allowed and counted as
  unpriced authorizations;
- the numeric ceiling cannot bound the cost of an unpriced authorization, so
  the Gateway account allowance and command timeout are its outer safeguards.

The option is valid only for `provider=gateway_sdk`. It does not bypass signer
authorization, credentials, discovery, request contracts, or the requirement
for SDK payment hooks when a numeric ceiling is requested.

## Consequences

- Operators opt in per launch; block authors cannot weaken spend policy.
- Result metadata distinguishes known authorized wei from the count of
  explicitly accepted unpriced authorizations.
- A missing price stops being an execution blocker only when the launcher uses
  the override. Missing routing or request/response contracts remain blockers.
- Decision 023's exact-ceiling rule remains the default and is amended only by
  this explicit exception.
