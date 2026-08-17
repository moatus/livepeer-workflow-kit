# Decision 002 — Defer Final Product Name to Publishing Approval

## Context

The roadmap asks Phase 1 to settle the product name, but naming also gates the PyPI
distribution name and external plugin publication. External publishing and the final
product name are explicit human touchpoints. Blocking repository convergence on that
touchpoint would prevent all internal gates without improving the product surface.

## Options

1. Choose a final external name autonomously before publishing approval.
2. Stop Phase 1 until the user supplies a name.
3. Use `Livepeer Agent Media` as the governing working name, keep the existing internal
   distribution identifier during development, and batch the final name decision with the
   first external publishing approval.

## Choice

Option 3. Naming does not block code, package, or gate work. No external package is
published under a provisional name.

## Governing text amended

- `../proposal/livepeer-agent-media-roadmap.md`, Phase 1 and human touchpoints.
- `../proposal/livepeer-agent-media-product-spec.md`, delivery/naming decision.
