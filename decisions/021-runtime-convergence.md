# Decision 021 — Runtime Convergence

Amended by Decision 023: `--max-price-wei` is an optional Gateway spend
ceiling, not a prerequisite; absence means unlimited SDK execution.

Amended by Decision 028: stock Roboflow `InferencePipeline` is the supported
long-lived video host alongside finite stock `ExecutionEngine` execution.

Amended by Decision 029: the core may expose transport-neutral persistent
capability sessions and synchronized-media library seams, while all dual-host
A/V coordination remains in an optional application that the core never
imports.

## Context

The kit drifted from "Livepeer capabilities as normal Roboflow blocks" into a
media execution platform surrounding Roboflow: a one-block text-completion
executor as the only authored-workflow path, a pack-specific supervised
`SessionRuntime`, a recipe registry whose generic runtime imports Auto-Clipper
directly, capability/task branching inside the Gateway SDK transport, five
provider-construction sites, static validation that rejected four of five
shipped goldens, and phase-gate/evidence machinery comparable in size to the
product code. Two independent audits on 2026-08-17 converged on the same
diagnosis: the architecture was upside-down relative to the intended product,
and the governing documents themselves would regenerate the drift.

## Decision

Adopt the Livepeer Roboflow Runtime Convergence Specification
(`docs/specifications/001-gateway-sdk-block-runtime-refactor.md`) as the normative
product design. In summary:

- Stock Roboflow is the only workflow engine. The kit is an additive plugin;
  native-only graphs bypass every Livepeer surface and behave identically with
  the plugin installed or absent.
- Livepeer capability access is task blocks → capability drivers →
  endpoint / gateway_sdk transports, behind one injected `LivepeerRuntime` per
  run with a closed-inventory `RunLimits` (deadline, cancellation, gateway
  maximum price, cumulative authorization counter).
- `gateway_sdk` execution requires a positive caller-declared
  `--max-price-wei`; absence fails closed. The public provider surface is
  exactly `endpoint` and `gateway_sdk`.
- Sessions, events, artifacts, and search become optional outer observation.
  Auto-Clipper and live A/V coordination are application packages above the
  core; the core never imports them.
- Migration is deletion-driven and vertical-slice-first, per the spec's
  migration plan and acceptance criteria.

## Supersessions

Where their product-facing contracts conflict with the specification, this
decision supersedes:

- Decision 004 — session-owned media lifecycle as core architecture.
- Decision 005 — runtime recipes as a core extension point.
- Decision 007 — the cumulative phase-5 real-network ecosystem proof
  structure.
- Decisions 010, 011, 012 — the `runner` provider and its recorded/bounded
  development modes as product surfaces.
- Decision 020 — its one-block executor scope only. Its command-wide native
  budget ledger, SDK-parity behavior, and fail-closed spend contracts remain
  in force and are carried into `RunLimits`.

The roadmap and product overview/specification in `../proposal/` are amended
to the spec's Section 2 product boundary. Historical evidence remains truthful
and immutable; it is history, not current instruction. Decision 015
(proportional rigor, tracer-bullet sequencing) remains in force and supports
this convergence.

## Consequences

- The one-block finite executor, pack/recipe core runtimes, the `runner`
  provider enum entry, duplicated provider construction, and default legacy
  block registrations are removed or quarantined per the spec.
- No new phase gates, evidence schemas, blind-evaluator harnesses, or recorded
  production modes are added during convergence; existing gates are frozen as
  history.
- `AGENTS.md` and `CLAUDE.md` (workspace and repo) are reduced to short
  working instructions pointing at the specification.
- This decision adds no gate, review ladder, or evidence requirement of its
  own. Completion is defined by the specification's acceptance criteria.
