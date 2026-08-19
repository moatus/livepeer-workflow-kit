# Decision 022 — SDK Upstream Spend Ceilings

Amended by Decision 023: SDK spend-control hooks gate requested ceiling
enforcement only; uncapped Gateway execution remains available on stock SDK
1.0.

## Context

Decision 021 requires Gateway SDK execution to fail closed unless the caller
declares a positive native spend ceiling and the kit can enforce it before
signer-side payment work. During Phase 9 the stock `livepeer-gateway` 1.0 API
did not expose a public per-call or persistent-session spend-control hook, so
the converged runtime kept Gateway SDK blocks non-executable rather than
patching private SDK internals.

The local upstream SDK branch `feat/caller-spend-ceilings` adds the public
shape the kit needs: `max_price` on runner calls and session/scope start
surfaces, plus an async `payment_authorizer` hook carrying a typed payment
attempt. That API is still subject to upstream review, so the kit cannot pin
to the branch or depend on a specific unreleased version.

## Decision

Integrate Gateway SDK spend controls through upstream public SDK hooks when
they are detected at runtime. The runtime factory inspects the installed SDK
signatures for `max_price` and `payment_authorizer` support on the required
call surfaces, wires one shared run authorizer into Gateway calls and
reservations, and passes the caller's run per-unit ceiling as `max_price`.

Older SDK installations remain fail-closed. When the required hooks are
absent, Gateway bindings are advertised as non-executable with
`sdk_spend_controls_unavailable`, and runtime construction does not proceed to
runner discovery, signer payment work, or SDK execution.

## Supersessions

This decision supersedes nothing. Decision 021 remains the governing runtime
convergence decision, including its provider boundary, fail-closed Gateway
budget requirement, and no-private-SDK-mutation constraint.

## Consequences

- `pyproject.toml` keeps the released dependency range
  `livepeer-gateway>=1.0,<2`; no unreleased SDK ref is committed.
- Catalog Gateway executability becomes truthful for the installed SDK:
  executable only when the required public spend-control hooks are present.
- Payment refusals and SDK price-ceiling failures map to distinct safe kit
  codes without exposing signer credentials or SDK internals.
- This decision adds no gate, evidence artifact, review ladder, or release
  process. Completion remains defined by the convergence specification's
  Phase 10 acceptance criteria.
