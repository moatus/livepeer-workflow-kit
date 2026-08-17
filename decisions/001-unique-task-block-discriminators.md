# Decision 001 — Unique Task-Block Discriminators

## Context

The wt-spec build plan required each task wrapper's `type` `Literal` to contain both
the task name and the wrapped provider/model name. Roboflow compiles all block manifests
into one discriminated union keyed by every `type` literal. Reusing the wrapped block's
literal in the wrapper creates a duplicate discriminator and makes plugin loading fail.

## Options

1. Put both names in the task wrapper and accept the discriminator collision.
2. Remove the old public name and break existing workflow JSON.
3. Give every task wrapper one unique canonical literal and keep the original block
   separately registered under its existing literal.

## Choice

Option 3. Task wrappers have unique task-oriented literals. Provider/model-named blocks
remain separately registered compatibility aliases. A contract test enumerates every
manifest literal and rejects duplicates.

## Governing text amended

- `../livepeer-roboflow-wt-spec/BUILD_PLAN.md`, section 5.
- `../proposal/livepeer-agent-media-roadmap.md`, Phase 1 compatibility rule.
- `../proposal/livepeer-agent-media-product-spec.md`, Roboflow block library.
- No product-boundary change: workflows remain vanilla Roboflow plugins and old workflow
  JSON remains loadable.
