# Decision 006 — Defer Faceless Channel Engine Until Recurring Runtime Proof

## Context

The Phase 5 roadmap names Faceless Channel Engine as the next bundle skill
after Auto-Clipper. A recurring channel engine implies more than composing
one-shot generation calls: it owns scheduling, idempotency, durable episode
state, per-episode budgets, recovery, and an approval-gated publishing handoff.

The current product has useful one-shot primitives, Foundation discovery, an
approval-gated Storyboard block, and the Auto-Clipper runtime recipe. It has not
implemented or proven the recurring-production contract. Publishing a skill
before that contract passes real-network and blind-agent evaluation would teach
agents to rely on behavior the product does not provide.

## Options

1. Publish a prompt-only Faceless Channel Engine skill over the available
   one-shot primitives.
2. Add scheduling and recurring state ad hoc inside the skill.
3. Keep the skill unshipped until a typed recurring-production recipe and its
   executable T2/T3 gates exist.

## Choice

Choose option 3.

- Do not ship or advertise a Faceless Channel Engine skill in Phase 5.
- Agents may explicitly compose approved one-shot primitives, but that surface
  is not presented as a reliable recurring channel engine.
- The trigger requires reviewed Foundation profiles for the required
  capabilities, live approval-gated Storyboard evidence, a typed recurring
  recipe with scheduling/idempotency/state/budgets/recovery, a full T2 loop,
  and a fresh repository-isolated T3 evaluation.
- External publishing remains a checksummed prepared handoff requiring
  separate approval.
- Realtime Voice Agent Loop remains independently gated by its roadmap latency
  and streaming-session trigger.

## Consequences and verification

- Phase 5 prepares the Foundation catalog, Storyboard block, release artifacts,
  and an executable trigger assessment without claiming the recurring product
  exists.
- `gates/phase-5/` fails if a Faceless Channel Engine skill is advertised
  before the prerequisites are executable.
- The future skill must use the stable CLI/session contracts; it does not
  justify an MCP server or workflow-owned scheduler.

## Governing text amended

- `../proposal/livepeer-agent-media-roadmap.md`, Phase 5 bundle-skill trigger.
- `../proposal/livepeer-agent-media-product-spec.md`, skill and CLI surface
  release boundary.
