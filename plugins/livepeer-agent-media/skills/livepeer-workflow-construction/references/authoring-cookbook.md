# Authoring Cookbook

Build portable, source-agnostic Roboflow workflow JSON through installed
resources and CLI verbs.

## Start From a Product Resource

List available packs/goldens, materialize one, and validate it:

```bash
livepeer-roboflow list --json
livepeer-roboflow build RESOURCE --output workflow.json --json
livepeer-roboflow validate workflow.json --json
```

Use `eject` when the selected pack explicitly supports editable export.

## Graph Boundary

Use a standard workflow image input for video frames. Add only capability and
post-processing blocks to the graph. Keep these outside the graph:

- file/URL/device/listener acquisition
- audio capture and PCM consumption
- source process lifecycle
- provider reservation/payment lifecycle
- session budgets, events, artifact manifest, and search index

The supervised runtime connects those concerns to the portable graph.

## Patterns

### Visual analysis

Use an image input, a task-named image-analysis block, and JSON outputs for
normalized events/results. Supply provider and capability selection as runtime
parameters.

### Transcript plus visual events

Keep the same image-only graph for visual work. Request transcription in the
pack/session contract; the runtime consumes the source's audio tap on the
shared timebase. Join results through session events/search, not a nonexistent
Roboflow audio kind.

### Transcript only

For one recording, prefer `transcribe`. Use a workflow session when streaming,
speaker/timeline events, durable artifacts, or budget supervision are required.

### Image only

Prefer `analyze` for one image. Use a workflow when multiple image steps,
branching, aggregation, or reusable portable JSON matter.

### Bounded text completion

Use the `text-completion-single-block` golden or
`WorkflowBuilder.text_completion`. The graph declares `prompt` and `provider`
as ordinary `WorkflowParameter` inputs and exposes `text`, `result`, `usage`,
and `events`. Keep `max_tokens` within 1..16 and use one non-streaming
operation. Execute with `run --workflow`; do not add provider implementation or
session-lifecycle nodes.
For an offline public T0/T1 check, select `provider=runner`, set
`--max-cost-usd 0`, and pass `--recorded-local`. That shipped fixture is
recorded and T2-ineligible; it is not a fallback or production provider.

## Parameters and Outputs

- Keep `provider`, task inputs, and output/session values parameterized.
- Select capability/offering from `search`, not a remembered catalog.
- Give every task-named wrapper block a unique `type` discriminator.
- Declare required artifacts and whether absence fails or degrades the pack.
- Route output directories through runtime inputs; never hardcode a repository
  path.
- Validate before every execution after editing JSON.

## Shareability Test

A portable visual workflow must run unmodified through a stock installed
Roboflow `InferencePipeline` and through the supervised session runtime. If it
requires a checkout import, custom source block, or audio kind, it is not a
valid product workflow.
