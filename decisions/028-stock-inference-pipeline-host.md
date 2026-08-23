# Decision 028 — Stock InferencePipeline Host

Date: 2026-08-22

## Status

Accepted.

Complemented by Decision 029. Synchronized audio may be composed by an
optional application through separate capability sessions, but the core
`stream` host adopted here remains a thin, video-only stock
`InferencePipeline` projection.

## Context

Decision 021 restored the product boundary to stock Roboflow workflow execution
with Livepeer as an additive block backend. That decision named stock Roboflow
as the only workflow engine, but its finite execution wording did not explicitly
cover Roboflow's long-lived video host.

Roboflow's public `InferencePipeline.init_with_workflow(...)` is the stock host
for source decoding, frame scheduling, prediction callbacks, finite-source EOF,
and persistent block instances across sequential frames. Supporting that host is
required for ordinary video workflows without creating a Livepeer pipeline
framework.

## Decision

Adopt the Stock Roboflow InferencePipeline Integration Specification
(`docs/specifications/003-stock-inference-pipeline.md`) as an amendment to the
Runtime Convergence product boundary.

The core has exactly two supported stock execution hosts:

- finite inputs plus workflow through stock Roboflow `ExecutionEngine`;
- video source plus workflow through stock Roboflow `InferencePipeline`, which
  owns source lifecycle and repeatedly invokes its persistent `ExecutionEngine`.

Native-only graphs remain transparent to Livepeer under both hosts. Mixed
graphs still use one provider-neutral `LivepeerRuntime` injected only through
normal Roboflow block initialization parameters. This decision does not
authorize a custom Livepeer frame loop, session runtime, stream manager, source
decoder, retry supervisor, recording provider, phase gate, or evidence schema.

## Consequences

The first implementation is a native stock-pipeline tracer only. It proves the
installed stock `InferencePipeline` host with finite local video and persistent
stock block state before any Livepeer runtime injection or public `stream` CLI
is added.
