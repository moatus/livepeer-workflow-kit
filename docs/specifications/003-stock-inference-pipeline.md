# Stock Roboflow InferencePipeline Integration Specification

Status: Adopted — authorized by Decision 028 — Stock InferencePipeline Host
(2026-08-22)
Builds on: the Runtime Convergence Specification
(`001-gateway-sdk-block-runtime-refactor.md`)  
Complemented by: Streaming Capability Sessions Specification and Synchronized
Media Ingress Specification; neither changes this specification's thin,
video-only core `stream` command
Scope: stock Roboflow `InferencePipeline` execution, Livepeer runtime injection,
the `livepeer-roboflow` CLI, and the workflow-construction skill

## 1. Purpose

Make stock Roboflow video pipelines a first-class product path without creating
a Livepeer pipeline framework.

The kit already gives agents a good finite-workflow experience:

```text
blocks -> author/build -> validate -> run -> result.outputs
```

That path uses Roboflow's native `ExecutionEngine`, but it initializes the
engine, executes it once, and exits. Roboflow's native
`InferencePipeline.init_with_workflow(...)` is the standard long-lived video
host: it owns video-source decoding, reconnection, buffering, frame metadata,
repeated workflow execution, prediction dispatch, and block-instance
persistence across frames.

This specification adds the corresponding agent experience:

```text
blocks -> author/build -> validate -> stream -> prediction outputs
```

The same portable workflow JSON and the same installed blocks work in both
paths. `ExecutionEngine` remains the finite primitive. `InferencePipeline`
becomes its long-lived stock Roboflow host. The kit adds only conditional
Livepeer runtime initialization and a thin CLI projection.

### 1.1 Relationship to Runtime Convergence

On adoption, this specification amends the Runtime Convergence product
boundary only to make the stock `InferencePipeline` host part of the core
supported experience and to give long-lived execution an honest timeout
scope. It does not reverse the ban on custom Livepeer orchestration. Live A/V
coordination, audio demux, rolling storage, platform ingest, and publication
remain application concerns, and the core still has only Roboflow's workflow
engine.

## 2. Product Invariants

The Runtime Convergence invariants remain in force, with the execution-host
model expanded as follows:

```text
finite inputs + workflow
  -> stock ExecutionEngine
  -> standard Roboflow outputs

video source + workflow + stock pipeline options
  -> stock InferencePipeline
       -> one persistent stock ExecutionEngine
       -> sequential frame executions
  -> standard Roboflow prediction outputs
```

For either host:

- Native-only workflows construct no Livepeer runtime and behave identically
  with the Livepeer plugin installed or absent.
- Mixed workflows receive one provider-neutral `LivepeerRuntime` through
  documented Roboflow block initialization parameters.
- Workflow JSON contains no source lifecycle, provider, credential, payment,
  session, recording, or pipeline-host policy.
- Roboflow owns workflow validation, block initialization, frame scheduling,
  stateful block behavior, selectors, branching, outputs, and pipeline
  lifecycle.
- Livepeer owns only its task blocks, drivers, provider transports, runtime
  factory, and safe CLI projection.
- There is no Livepeer frame loop, workflow loop, retry supervisor, session
  state machine, or alternate execution engine.

`InferencePipeline` is not a second workflow engine. It creates and repeatedly
invokes Roboflow's `ExecutionEngine` while preserving its block instances.

## 3. Product Surface

### 3.1 Finite execution stays unchanged

`livepeer-roboflow run` remains the normal command for one image, a finite
media file, a bounded audio chunk, a batch, and workflow verification.

No phase in this specification may regress its command shape, output contract,
native passthrough, conditional runtime injection, provider behavior, or
runtime-close guarantees.

### 3.2 Streaming execution

Add one command:

```text
livepeer-roboflow stream --workflow WORKFLOW.json --source SOURCE [options]
```

Minimum public options:

- `--workflow PATH`: portable Roboflow workflow JSON;
- `--source SOURCE`: one stock-supported file, stream URL, or device
  reference;
- repeatable `--input KEY=JSON_VALUE`: declared `WorkflowParameter` values;
- `--max-fps POSITIVE_DECIMAL`: optional stock pipeline frame-rate limit;
- `--provider endpoint|gateway_sdk`: only for a workflow containing Livepeer
  blocks;
- `--max-price-wei POSITIVE_INTEGER`: optional cumulative Gateway ceiling for
  the lifetime of this pipeline process;
- `--allow-unpriced-gateway-spend`: existing explicit override;
- `--operation-timeout-seconds POSITIVE_DECIMAL`: maximum duration of each
  Livepeer capability operation in a long-lived pipeline, in `(0, 3600]`
  seconds with the current runtime default of 5;
- `--json`: emit the machine-readable streaming output described below.

The first implementation supports one source. Roboflow's direct Python API
continues to support the wider source forms it exposes; the CLI does not need
to mirror every `InferencePipeline` option before the basic path is useful.

The command passes the source directly to stock
`InferencePipeline.init_with_workflow`. Source normalization may be performed
beforehand with `resolve-source`, but `stream` must not implement its own
decoder, reconnect loop, relay, or source process.

### 3.3 Workflow contract

A stream workflow uses ordinary Roboflow inputs:

- a `WorkflowImage` input, conventionally `image`, populated by
  `InferencePipeline` for each frame;
- a video-metadata input, conventionally `video_metadata`, populated by
  `InferencePipeline` when the graph declares or consumes it;
- optional `WorkflowParameter` inputs supplied once through `--input` and
  reused by the stock pipeline.

The workflow uses stock blocks for tracking, buffering, temporal analytics,
gating, rate limiting, and sinks. Livepeer image or text blocks appear as
normal downstream task blocks. Expensive Livepeer calls should normally be
placed after stock gates or rate limiters; this is authoring guidance, not a
runtime admission rule.

### 3.4 Machine-readable output

An indefinite process cannot return one terminal JSON document containing all
predictions. With `--json`, stdout is JSON Lines:

- one `prediction` record per stock prediction callback, containing the
  serialized Roboflow workflow output and source/frame metadata already
  supplied by Roboflow;
- one final `summary` record on finite-source EOF or orderly termination,
  containing terminal state and prediction count;
- no logs, status prose, credentials, provider internals, or raw exceptions on
  stdout.

The CLI projection must not reinterpret block outputs. The complete serialized
Roboflow output is nested unchanged in each prediction record. Operational
logs and stock status updates go to stderr. A terminal pipeline or Livepeer
failure produces a safe error record and a non-zero exit status.

The Python integration path receives the ordinary Roboflow prediction callback
without a kit-specific result model.

## 4. Thin Integration Design

Add one focused integration module, analogous to `workflow_executor.py`, with
these responsibilities only:

1. Load the portable workflow unchanged.
2. Parse declared non-image workflow parameters using the existing input
   parser.
3. Detect whether the installed graph contains a Livepeer block.
4. Configure normal `WORKFLOWS_PLUGINS` discovery.
5. Create a deferred runtime reference only for a mixed graph.
6. Call the public stock API:

   ```python
   InferencePipeline.init_with_workflow(
       video_reference=source,
       workflow_specification=workflow,
       image_input_name=image_input_name,
       video_metadata_input_name=video_metadata_input_name,
       workflows_parameters=parameters,
       workflow_init_parameters=init_parameters,
       on_prediction=on_prediction,
       status_update_handlers=status_handlers,
       max_fps=max_fps,
       serialize_results=True,
   )
   ```

7. For a mixed graph, create the runtime through the one package runtime
   factory, bind it before `pipeline.start(...)`, and inject it with the same
   `livepeer_runtime_init_parameters(...)` helper used by finite execution.
8. Delegate start, frame execution, EOF, reconnection, prediction dispatch,
   termination, and joining to the stock pipeline.
9. On completion, interruption, initialization failure, or pipeline failure,
   terminate/join the stock pipeline as applicable and close the Livepeer
   runtime exactly once.

The module may accept an injectable `pipeline_factory` for offline tests, just
as finite execution accepts an injectable engine factory. It must not wrap
frames, collect unbounded predictions, implement A/V timebases, or depend on
`SessionRuntime` or `livepeer_roboflow.ingest`.

### 4.1 Public initialization seam

Direct Roboflow users must not be forced through the CLI. Expose one small
package API that returns the documented namespaced initialization parameters
for an already-created Livepeer runtime. The existing
`livepeer_runtime_init_parameters(runtime)` helper may become that supported
API; do not create a second registry or plugin loader.

A direct user should be able to use stock Roboflow like this:

```python
runtime = create_livepeer_runtime(..., execution_mode="pipeline", ...)
try:
    pipeline = InferencePipeline.init_with_workflow(
        video_reference=source,
        workflow_specification=workflow,
        workflow_init_parameters=livepeer_runtime_init_parameters(runtime),
        on_prediction=on_prediction,
    )
    pipeline.start()
    pipeline.join()
finally:
    close_runtime_sync(runtime)
```

The exact context-management spelling may differ. The architectural
requirement is that this remains stock `InferencePipeline` plus one normal
plugin initialization mapping.

### 4.2 Stock API compatibility

The project currently pins `inference==1.2.11`, where
`InferencePipeline.init_with_workflow(...)` is a public, experimental API. The
integration targets that pinned public signature directly. It must not add a
version-adapter framework or reach into private pipeline internals. The real
stock-pipeline acceptance test is the compatibility check; an `inference`
upgrade that changes the surface must update the pin, integration, and test in
one focused change.

## 5. Long-Lived Runtime Limits

The current finite runtime starts one command-wide deadline. Reusing that
unchanged would make an otherwise healthy long-lived pipeline permanently fail
after the deadline, currently five seconds by default.

Pipeline execution therefore uses these minimal scope rules:

- one `LivepeerRuntime` is created per pipeline process and closed once;
- cancellation and Gateway authorization counters live for the pipeline
  lifetime;
- `max_price_wei`, when supplied, is cumulative across that lifetime;
- each Livepeer capability call receives its own deadline derived from
  `operation_timeout_seconds`;
- concurrent calls have independent deadlines but share the thread-safe
  cumulative authorization counter;
- when the cumulative ceiling would be exceeded, authorization fails before
  signer I/O;
- pipeline termination cancels in-flight Livepeer operations before runtime
  closure;
- omitting a ceiling retains the existing explicitly unlimited Gateway
  behavior.

This specification amends the closed `RunLimits` inventory only as required to
represent the two scopes cleanly. The implementation must keep one runtime
class and one provider/runtime factory. A minimal acceptable representation is
a pipeline-lifetime limit object holding cancellation and spend state plus a
locally computed deadline for each `execute(...)` call. It is not acceptable
to create a runtime per frame, mutate one shared deadline across concurrent
calls, or add a pipeline session manager.

Finite `run` retains its existing command-wide deadline semantics.
The streaming operation bound uses the current runtime's `(0, 3600]` range,
not the obsolete `(0, 5]` parser retained in `finite_workflow.py`; that dead
parser is not on the current `run` path and is removed with the competing
legacy path in the final phase.

## 6. Block Compatibility

All Livepeer blocks remain ordinary Roboflow Workflow blocks and must
initialize under both stock hosts. That does not mean every block should run
once per video frame.

`InferencePipeline` preserves block instances, so registered blocks that are
meaningful on sequential frames must be reentrant across repeated `run(...)`
calls. One-shot lifecycle guards, such as a block-instance counter that
refuses a second paid operation, are incompatible with the stock pipeline.
Spend and operation limits belong to the injected runtime, not mutable
allowances on a block instance. Per-invocation media preparation must also
clean up temporary resources; a finite-run leak becomes unbounded in a live
pipeline.

- Frame-compatible image blocks consume the pipeline's image input directly.
- Text, generation, and generic Gateway blocks are valid downstream blocks
  and should normally be protected by stock conditions and rate limits.
- Local finite-media blocks may consume constant workflow parameters or paths
  emitted by other blocks when those values are meaningful per invocation.
- Audio blocks remain valid bounded-input blocks, but stock Roboflow
  `InferencePipeline` does not inject a stream's audio track. Native live-audio
  demux and A/V synchronization are not claimed by this specification.

The catalog and skill must state the last limitation plainly. This
specification must not revive source, PCM, transcription-session, transcript
output, A/V coordinator, or capture blocks to conceal it. A later audio-input
specification may extend Roboflow-compatible input hosting if there is a
concrete product requirement.

## 7. Failure and Lifecycle Semantics

- Workflow loading and validation failures occur before source or provider
  work where the stock API permits.
- A native-only workflow ignores Livepeer credentials and constructs no
  runtime.
- A mixed workflow with missing provider configuration fails before the first
  paid operation with the existing safe provider error.
- Stock source connection and pipeline status errors retain their stock
  meaning and are projected safely; the kit does not translate them into
  session states.
- A fatal workflow or Livepeer error terminates the CLI-owned pipeline and
  exits non-zero. The CLI must not spin and emit the same paid failure for
  every subsequent frame.
- `SIGINT` and `SIGTERM` request stock pipeline termination, cancel the
  Livepeer runtime, join owned threads, and close resources once.
- Finite-source EOF completes successfully after pending prediction dispatch
  and stock pipeline flush.

## 8. Development Plan

Each phase below is one focused workload that one agent can complete in one
change. Each phase lands its tests with its implementation and leaves the full
offline suite green. Phases are sequential because every phase uses the public
surface proved by the previous one. No new gate runner, evidence schema,
recorded provider, or review framework is introduced.

### Phase 1 — Native stock-pipeline tracer

Tasks:

1. Add the authorizing decision for this specification and update the
   governing product boundary to name both stock execution hosts.
2. Add the thin pipeline integration module from Section 4 using only the
   public `InferencePipeline.init_with_workflow` API in the installed pinned
   Roboflow package.
3. Reuse portable workflow loading, input parsing, plugin configuration, and
   safe stock-error handling from finite execution rather than copying them.
4. Support one local finite video source, one image input, optional video
   metadata, fixed workflow parameters, `max_fps`, and a prediction callback.
5. Add a tiny deterministic video fixture generated or checked into test
   fixtures; tests must not use a camera, network stream, or model container.

Acceptance criteria:

1. A native-only workflow processes at least three sequential frames through
   stock `InferencePipeline`, reaches finite-source EOF, and returns one
   callback per processed frame.
2. The same workflow has equivalent declared outputs with the Livepeer plugin
   loaded and absent.
3. Instrumentation proves the Livepeer runtime factory is never called for the
   native-only graph.
4. A test proves one stock stateful block instance observes more than one
   frame; repeatedly constructing `ExecutionEngine` per frame cannot satisfy
   the test.
5. The integration imports no `SessionRuntime`, ingest runner, legacy source
   block, private Roboflow module, or vendored checkout.
6. Existing `run` tests and the full offline suite remain green.

### Phase 2 — Livepeer runtime in the stock pipeline

Tasks:

1. Inject the current deferred Livepeer runtime reference through
   `workflow_init_parameters` only when the workflow contains a Livepeer
   block.
2. Extend the one runtime factory with an explicit pipeline execution mode and
   implement the Section 5 operation-deadline semantics.
3. Connect stock pipeline termination to runtime cancellation and close the
   runtime exactly once across every exit path.
4. Stop the CLI-owned pipeline on a fatal Livepeer block failure.
5. Test with fake application clients/transports only; make no network or paid
   calls.

Acceptance criteria:

1. A workflow containing a stock step and a repeatable Livepeer text step
   processes multiple frames through the real stock pipeline with one runtime
   instance and one set of persistent block instances; frame-oriented block
   compatibility is completed separately in Phase 3.
2. The runtime is injected once and closed exactly once on finite EOF,
   explicit termination, provider failure, operation timeout, and source
   or pipeline-start failure after runtime creation.
3. Two concurrent fake Livepeer calls receive independent operation deadlines
   and share one cumulative Gateway authorization counter without races.
4. A requested cumulative ceiling rejects the first over-ceiling operation
   before signer I/O; omitting the ceiling remains unlimited.
5. A five-second operation timeout does not expire the pipeline itself: a fake
   Livepeer operation invoked after the pipeline has existed longer than five
   seconds still receives a fresh deadline.
6. Finite `run` deadline, cancellation, spend, and close-once tests remain
   unchanged and green.

### Phase 3 — Registered-block pipeline compatibility

Tasks:

1. Inventory every block returned by default `load_blocks()` by required
   input: per-frame image, constant workflow parameter, or bounded media path.
2. Prove every registered block initializes through the normal plugin/runtime
   parameters under stock `InferencePipeline` when its declared inputs are
   available.
3. Remove block-instance one-shot guards from frame-compatible blocks; keep
   paid-operation and spend enforcement in the shared runtime.
4. Make per-frame media preparation clean up temporary files and directories
   after provider consumption unless the block explicitly declares a returned
   artifact.
5. Exercise the shared runtime from the stock workflow thread pool and fix
   loop-affinity or client-sharing defects without adding a second runtime or
   one runtime per worker.

Acceptance criteria:

1. A matrix test covers every default registered Livepeer block and proves it
   can initialize in a stock pipeline host with its documented inputs; blocks
   not meaningful per frame remain bounded-input blocks and are labeled
   honestly rather than rejected by the host.
2. Every frame-compatible Livepeer image block processes at least three
   sequential frames through one preserved block instance and one injected
   runtime without a lifecycle-limit error or stale repeated result.
3. At least two Livepeer operations invoked concurrently from stock workflow
   workers complete without event-loop affinity errors, client corruption, or
   authorization-counter races.
4. A repeated-frame test proves temporary media preparation remains bounded
   and leaves no per-frame temporary directory behind after successful or
   failed operations.
5. No registered block constructs a provider, owns a runtime deadline or
   spend counter, or closes the shared runtime.
6. Audio and other bounded-media blocks remain usable in ordinary workflows,
   but neither catalog nor skill claims that stock `InferencePipeline`
   supplies a live audio track.

### Phase 4 — Agent-facing `stream` command

Tasks:

1. Add the Section 3 `stream` CLI with the minimum option set only.
2. Reuse `validate`, block detection, provider validation, `.env` loading, and
   error redaction from the finite path.
3. Implement JSON Lines prediction, summary, and safe terminal-error output;
   keep logs and stock status updates on stderr.
4. Handle finite EOF, `SIGINT`, and `SIGTERM` through stock termination and
   the shared cleanup path.
5. Add concise `--help` text that identifies the command as stock Roboflow
   `InferencePipeline` execution.

Acceptance criteria:

1. A clean agent can run a local video workflow with exactly `validate` then
   `stream --workflow ... --source ... --json`; stdout parses one JSON object
   per line and contains only the documented records.
2. Each prediction record contains the complete serialized stock Roboflow
   workflow output without field rewriting, plus source/frame identity.
3. Finite EOF emits one successful summary and exits 0; a fatal workflow,
   source, or provider failure emits one safe terminal error and exits non-zero.
4. Interrupt tests prove termination, thread join, cancellation, and runtime
   closure occur once with no orphan worker threads.
5. Native-only usage requires and touches no provider option; mixed usage
   rejects missing or invalid provider options with the existing safe codes.
6. The command exposes no session id, duration supervisor, retry policy,
   artifact manifest, search index, recipe, runner URL, or capture backend.

### Phase 5 — Workflow examples and skill parity

Tasks:

1. Add one small portable streaming workflow example built from installed
   stock blocks and one Livepeer image block, with stock gating or rate
   limiting before the Livepeer call where available.
2. Add one native stateful example that demonstrates why the persistent
   pipeline host matters without requiring credentials or a model download.
3. Extend the skill with the parallel finite/stream decision and the short
   happy path from Section 1.
4. Document block suitability honestly: frame inputs, gated expensive calls,
   constant parameters, and the lack of stock live-audio injection.
5. Add a direct-Python example using stock `InferencePipeline` plus the public
   Livepeer initialization mapping.

Acceptance criteria:

1. Both examples complete `build` or copy -> `validate` on a clean install;
   the native example runs offline against the test video.
2. The mixed example runs through a fake Livepeer client in permanent offline
   tests and produces declared outputs across multiple frames.
3. A clean-agent test following only the skill discovers the required block,
   validates the workflow, selects `stream` for the video source, and reads
   prediction JSON Lines without inspecting repository source.
4. Every command and option shown by the skill exists and matches actual CLI
   output.
5. The skill does not teach source/capture/session blocks, a Livepeer frame
   loop, custom A/V orchestration, or provider fields in workflow JSON.
6. The direct-Python example calls stock
   `InferencePipeline.init_with_workflow`, not a kit-defined pipeline class.

### Phase 6 — Remove the competing pipeline path

Tasks:

1. Delete or reduce the old `livepeer_roboflow.ingest.pipeline` implementation
   after all current callers use the new integration.
2. Remove `AVInferencePipelineRunner`, SessionRuntime timebase coupling,
   legacy initializer translation, unbounded prediction collection, and old
   pipeline-only test fixtures.
3. Update README, templates, golden metadata, and package contents so they
   describe `run` and `stream` as the two stock hosts and no longer claim the
   old supervised session path.
4. Retain source normalization only as an optional preflight utility; it must
   not own pipeline execution.
5. Run a final structural and behavior audit for duplicate executors or
   lifecycle owners.

Acceptance criteria:

1. Exactly two supported execution entrypoints remain: finite
   `ExecutionEngine` and long-lived stock `InferencePipeline`; both use the
   same workflow loader, plugin registry, runtime detector, runtime factory,
   and error projection.
2. No production pipeline path imports `SessionRuntime`, runtime recipes,
   `AVInferencePipelineRunner`, legacy source/capture/session blocks, or the
   vendored Roboflow checkout.
3. There is exactly one call site responsible for constructing a Livepeer
   runtime for CLI execution and one shared initialization-parameter helper;
   host-specific code selects lifecycle mode but does not construct providers.
4. Native-only parity, finite mixed execution, persistent stateful execution,
   mixed Livepeer streaming, limits, cancellation, JSON Lines, CLI help,
   packaging, and skill-contract tests all pass in the ordinary offline suite.
5. `python -m compileall` succeeds for production packages, the wheel contains
   the updated skill/examples, and no historical pipeline runner is presented
   as a product entrypoint.
6. The final implementation adds no custom workflow engine, stream decoder,
   source block, session schema, event store, pipeline manager, daemon API, or
   model container lifecycle.

## 9. Phase Dependencies

```text
Phase 1: native stock tracer
  -> Phase 2: Livepeer injection and limits
    -> Phase 3: registered-block compatibility
      -> Phase 4: public CLI
        -> Phase 5: examples and skill
          -> Phase 6: remove competing path and close
```

Each phase is deliberately vertical and independently demonstrable. An agent
finishing a phase must not begin the next phase merely to make its acceptance
criteria pass.

## 10. Non-Goals

- Reimplementing `InferencePipeline`, `ExecutionEngine`, video decoding,
  buffering, reconnects, frame dropping, batching, or prediction dispatch.
- A Livepeer pipeline class, session runtime, stream manager, daemon, control
  API, job database, or durable event model.
- VDO.Ninja/WebRTC signaling, browser permission handling, platform auth,
  RTMP publication, clip publication, or rolling broadcast storage.
- Native audio-track injection, A/V synchronization, diarized streaming
  sessions, or transcript accumulation. These require a separate focused
  Roboflow-compatible input design.
- Exposing every stock pipeline tuning option in the first CLI.
- Multi-source CLI support in the first implementation.
- Remote cameras or live network streams in ordinary tests. Automated tests
  use finite local media; live-source verification is an explicit manual
  operation.
- New capability drivers or provider protocols.
- New gates, evidence schemas, recorded providers, or blind-evaluation
  frameworks.

## 11. Completion Definition

This specification is complete when:

1. An agent can use the same installed catalog and portable workflow JSON for
   finite `run` or continuous `stream` execution.
2. `stream` is demonstrably stock Roboflow `InferencePipeline`, preserving
   block instances and state across sequential frames.
3. Native-only streams are completely transparent to Livepeer.
4. Mixed streams use normal Livepeer blocks through one injected runtime, with
   per-operation timeouts, pipeline-lifetime cancellation and spend accounting,
   and close-once cleanup.
5. Direct Python users can combine stock `InferencePipeline` with the Livepeer
   plugin through one documented initialization mapping.
6. The old SessionRuntime-coupled pipeline path is gone or explicitly
   historical, and no replacement Livepeer orchestration framework exists.
7. The skill presents `run` and `stream` as two natural stock Roboflow hosts,
   with the same discover -> author -> validate -> execute experience.
