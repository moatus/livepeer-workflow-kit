# Decision 023 — Optional Spend Ceiling

## Context

Decisions 020, 021, and 022 required every Gateway SDK execution to include a
positive `--max-price-wei` because stock `livepeer-gateway` 1.0 did not expose
public spend-control hooks. That made the ceiling a prerequisite for ordinary
Gateway execution rather than an optional caller guardrail.

Stock Gateway SDK 1.0 can execute text and audio calls without per-call spend
controls. The kit also has feature-detected support for the local upstream
branch that adds `max_price` and `payment_authorizer`, so it can enforce a
ceiling when those hooks are present.

## Decision

Make the Gateway wei ceiling a caller option, not a prerequisite. Gateway SDK
execution without `--max-price-wei` is the default, maps to
`RunLimits.max_price_wei=None`, and must work on stock `livepeer-gateway` 1.0
without passing spend-control keyword arguments.

When a caller supplies `--max-price-wei`, the kit treats it as an exact
command-wide native ceiling. It passes the ceiling through detected public SDK
spend-control hooks and uses the shared `RunLimits` authorization counter. If
the installed SDK cannot enforce the requested ceiling, execution fails closed
with `sdk_spend_controls_unavailable` before provider work. Requested ceilings
are never silently dropped.

Account allowance and command timeout remain outer backstops. In unlimited
mode, the SDK account allowance bounds real-world spend outside the kit while
the run timeout bounds duration; when SDK payment attempts expose wei pricing,
the kit still accumulates `authorized_wei` for honest provider metadata.
Branch SDK unlimited mode may therefore pass `payment_authorizer` without
`max_price`: no ceiling is being represented to the SDK, but exposed payment
attempts, including zero-wei attempts, remain observable and approved under
the unlimited contract. Stock no-ceiling execution still omits both unsupported
spend-control keyword arguments.

## Supersessions

This decision amends the required `--max-price-wei` contracts in Decisions 020,
021, and 022. Their shared ledger, timeout, credential-safety, public SDK hook,
and fail-closed requested-ceiling behavior remain in force.

## Consequences

- `pyproject.toml` keeps the released dependency range
  `livepeer-gateway>=1.0,<2`; no unreleased SDK ref is committed.
- Gateway text and audio bindings are executable on stock SDK 1.0; Gateway
  image remains fail-closed until a supported image payload contract exists.
- SDK spend-control feature detection gates only requested ceiling enforcement.
- This decision adds no gate, evidence artifact, review ladder, or release
  process. Completion remains defined by the convergence specification's
  Phase 11 acceptance criteria.
