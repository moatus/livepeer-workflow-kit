# Decision 024 — Advertised Capability Access

## Context

The Livepeer network advertises more single-shot and persistent applications
than the kit's typed Roboflow blocks currently cover. Discovery feeds identify
apps, modes, capacity, price, and URLs, but they do not publish request or
response schemas. That leaves agents blocked whenever a useful advertised app
has no promoted typed block, even though the Gateway SDK can route a
single-shot JSON call by app id.

Decision 021 and Decision 023 already set the governing runtime boundary:
Livepeer capability access must flow through blocks, drivers, provider
transports, one injected `LivepeerRuntime`, and optional Gateway spend
ceilings. Workflow JSON must not carry credentials, provider internals, or
payment state.

## Decision

Adopt the Livepeer Advertised Capability Access Specification
(`docs/specifications/002-advertised-capability-access.md`) as the normative
plan for exposing advertised network apps through the kit.

Phase 1 adds `roboflow_livepeer_blocks/livepeer_gateway_call@v1`, a raw
single-shot Gateway block backed by a passthrough JSON driver. The caller owns
payload correctness; catalog profiles and later typed promotions make common
apps easier to use without making them prerequisites. Persistent generic calls
remain out of scope until a concrete consumer exists.

Paid live probes, smoke tests, and blind validation runs remain explicit manual
operations requiring written user spend approval and an approximate budget
before they run. Offline permanent tests use fake SDKs and fixtures only.

## Supersessions

This decision supersedes nothing. Decisions 021 through 023 remain in force,
including the block -> driver -> transport dependency direction, the closed
`RunLimits` inventory, the optional requested Gateway ceiling, and the ban on
credentials or provider internals in workflow JSON.

## Consequences

- Agents have an immediate escape hatch for advertised single-shot Gateway
  apps while higher-value apps are researched and promoted to typed blocks.
- The CLI catalog remains the source of truth; interface profiles are kit data,
  not skill prose or separate process artifacts.
- Live criteria in the specification are manual spend-gated notes, never
  ordinary suite tests.
- This decision adds no gate, evidence schema, review ladder, or release
  process. Completion remains defined by the specification's phase acceptance
  criteria.
