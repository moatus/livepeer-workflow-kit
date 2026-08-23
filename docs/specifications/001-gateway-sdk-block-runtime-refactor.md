# Livepeer Roboflow Runtime Convergence Specification

Status: Adopted — authorized by Decision 021 — Runtime Convergence
(2026-08-17); amended by Decision 028 — Stock InferencePipeline Host
(2026-08-22) and Decision 029 — Streaming Capability Sessions and Media
Coordination (2026-08-23)
Supersedes: the Gateway-SDK-only block-runtime refactor draft  
Related decisions: Decision 015 — Proportional Rigor, Decision 020 — SDK
Parity and Agent Spend Autonomy, and Decision 028 — Stock InferencePipeline
Host; companion specifications 004 and 005 govern retained capability
sessions and optional synchronized-media composition
Scope: `livepeer-workflow-kit` authoring, Roboflow execution, Livepeer blocks,
provider transports, and the agent skill

## 1. Purpose

Restore the kit to one simple product: a general stock-Roboflow application
with Livepeer supplied as an additive block backend.

1. An agent discovers installed stock, third-party, and Livepeer blocks through
   the bundled skill and CLI.
2. The agent authors ordinary, portable Roboflow workflow JSON.
3. Stock Roboflow validates and executes the graph.
4. A native-only graph executes with no Livepeer provider, configuration, or
   runtime involvement.
5. In a mixed graph, only Livepeer blocks delegate capability work to one
   injected runtime.
6. That runtime uses the caller-selected `endpoint` or `gateway_sdk` backend.
7. Every block returns through normal Roboflow selectors and outputs.

The kit is an adapter between Roboflow and Livepeer. It is not a second
workflow engine, session platform, evidence platform, or application framework.

This specification retains the valid dependency inversion from the earlier
Gateway SDK draft: domain and application-protocol behavior belongs to
capability drivers, while provider transports own provider mechanics. It also
addresses the larger product drift that draft did not cover: disconnected
block discovery, a one-block executor, pack-specific runtimes, duplicated
provider construction, and mandatory session/event/artifact machinery.

Implementation of this specification changes the product boundary described
by the current roadmap and orientation documents. Those documents must be
aligned before this specification is treated as implemented product policy.

## 2. Product Boundary

### 2.1 Core invariant

The core product invariant is:

```text
finite inputs + workflow [+ Livepeer runtime options when required]
  -> stock Roboflow ExecutionEngine
  -> standard Roboflow outputs

video source + workflow + stock pipeline options
  [+ Livepeer runtime options when required]
  -> stock Roboflow InferencePipeline
       -> persistent stock Roboflow ExecutionEngine
       -> sequential frame executions
  -> standard Roboflow prediction outputs
```

Installing or loading the Livepeer plugin is additive. It must not replace,
wrap, restrict, reinterpret, or require configuration for stock or third-party
Roboflow blocks. A graph containing no Livepeer block must execute as if the
plugin were not installed.

The following is an optional observation layer, not part of block execution:

```text
completed run -> optional events + artifacts + search index
```

A workflow must remain valid and executable when run recording is disabled.
Blocks must not communicate through session records, event logs, artifact
manifests, or search indexes.

### 2.2 Roboflow owns orchestration

Roboflow owns:

- workflow JSON and its portable schema;
- graph validation;
- step ordering, selectors, branching, and data flow;
- workflow inputs and block outputs;
- normal execution state and block lifecycle;
- composition with stock and third-party Roboflow blocks.

The kit must not duplicate these responsibilities in a finite-workflow
validator, pack runtime, recipe runtime, or session state machine.

### 2.3 Livepeer owns capability access

The kit owns only the integration necessary to make Livepeer capabilities
usable as normal Roboflow blocks:

- task-named typed blocks;
- a machine-readable installed block catalog;
- capability-specific drivers;
- endpoint and Gateway SDK transports;
- one provider-neutral runtime injected only when an execution contains
  Livepeer blocks;
- minimal run-time provider, timeout, and payment authorization options;
- stable, safe CLI projection around Roboflow results.

### 2.4 The skill owns the agent experience

An agent should need to understand only:

1. how to discover available blocks;
2. how to author or adapt Roboflow workflow JSON;
3. how to validate it;
4. how to run any normal Roboflow graph and, only when it uses Livepeer blocks,
   choose a Livepeer provider;
5. how to read standard outputs and actionable errors.

Terms such as ledger, signer tick, SDK candidate, retained session, testing
tier, gate, evidence schema, and roadmap milestone are internal implementation
or release concerns. They must not be required knowledge in the skill's normal
authoring path or in portable workflow JSON.

## 3. Current Problems to Remove

The refactor is necessary because the current tree presents several competing
architectures:

- `run --workflow` is a one-block text-completion canary rather than a general
  Roboflow executor;
- pack execution uses a separate supervised `SessionRuntime`;
- runtime recipes create another extension surface and the generic runtime
  imports Auto-Clipper directly;
- the default plugin registers legacy source, capture, transform, session, and
  task blocks together;
- capability discovery is not a complete block-authoring catalog;
- block, CLI, adapter, and provider modules construct providers in multiple
  places;
- Gateway SDK transport code branches on capability tasks and contains domain
  protocol logic;
- direct CLI verbs can follow paths different from authored blocks;
- validation rejects several shipped authoring examples or requires run-time
  payment options during static validation;
- ordinary Roboflow execution can be made to pass through kit-specific
  admission, provider, or runtime machinery even when no Livepeer block needs
  it;
- session, event, artifact, search, testing-tier, and evidence concerns leak
  into the normal execution and agent surfaces.

The implementation must replace these paths. Adding a new runtime beside them
does not satisfy this specification.

## 4. Target Architecture

```text
Agent
  -> bundled skill
    -> installed Roboflow block catalog
      -> portable Roboflow workflow JSON
        -> stock Roboflow execution engine
          -> stock or third-party block (normal execution)
          -> Livepeer task block
            -> injected LivepeerRuntime
              -> capability driver
                -> endpoint transport
                -> Gateway SDK transport

Optional, outside block execution:
  Roboflow run result -> run recorder -> events/artifacts/search
```

There is one workflow execution engine: stock Roboflow. The kit may provide a
thin CLI host for that engine, but not a second executor. There is one runtime
factory and one provider construction path for graphs that use Livepeer. A
native-only graph calls neither.

## 5. Core Interfaces

Names below are normative in responsibility, not necessarily final Python
identifiers.

### 5.1 Task block

A Livepeer task block owns only its public Roboflow contract:

- one unique task-named discriminator;
- typed inputs, defaults, and outputs;
- a stable capability-driver identifier;
- mapping normalized driver data to declared outputs.

The block must not:

- discover providers or applications;
- read credentials;
- construct SDK objects or HTTP clients;
- implement payment, retry, or provider fallback;
- create session, event, artifact, search, or evidence records;
- contain endpoint-versus-Gateway execution branches;
- expose provider internals in portable workflow JSON.

Provider selection is a run option. It is not a required workflow input.
Per-block provider overrides are out of scope until a demonstrated workflow
requires them.

### 5.2 Installed block catalog

The installed Roboflow environment is the source of truth for authoring. The
CLI must expose at least:

```text
livepeer-roboflow blocks --json
livepeer-roboflow describe-block BLOCK_TYPE --json
```

For every installed block for which the stock registry exposes metadata, the
catalog returns:

- exact discriminator and version;
- human-readable purpose;
- typed input schema and defaults;
- typed output schema.

For each Livepeer task block it additionally returns:

- an explicit Livepeer origin marker;
- capability and driver identifier;
- supported providers;
- currently executable provider bindings with an actionable reason when not
  executable.

The catalog is derived from the actual installed Roboflow registry, block
manifests, and Livepeer bindings. It must not be a manually maintained second
list that can disagree with the host. Missing optional metadata from a stock or
third-party block must not cause that block to be rejected or treated as a
Livepeer capability.

The authoring catalog produces exactly one canonical discriminator per block:
the lowercase package-qualified form `<block_source>/<task_name>@v<major>`.
Class-name literals and historical short names may continue to be accepted by
the installed registry only as compatibility aliases. The catalog lists every
such retained alias under `deprecated_aliases` with its canonical discriminator;
new workflow JSON should use only the canonical discriminator.

Provider capability discovery may contain offerings that have no installed
driver. Such offerings are discoverable but clearly non-executable. Capability
discovery and block discovery are distinct surfaces linked by exact block and
driver identifiers.

### 5.3 Capability driver

A capability driver owns domain and published application-protocol behavior:

```python
class CapabilityDriver(Protocol):
    driver_id: str

    async def prepare(
        self,
        inputs: Mapping[str, Any],
        *,
        deadline: float,
    ) -> PreparedCapabilityCall: ...

    async def invoke(
        self,
        application: ApplicationClient,
        prepared: PreparedCapabilityCall,
    ) -> RawCapabilityResult: ...

    def normalize(
        self,
        result: RawCapabilityResult,
    ) -> Mapping[str, Any]: ...
```

Drivers own only behavior required by a concrete capability:

- local input validation and bounded preparation;
- request encoding;
- a published single-shot or persistent application protocol;
- domain-result validation and normalization.

Drivers bind protocol families rather than model names when applications share
a contract. Do not pre-design a universal protocol taxonomy. Add a primitive
only when a concrete second implementation requires it.

Drivers must not:

- read credentials or construct provider clients;
- own discovery, candidate ordering, payment, or provider retry policy;
- create an independent deadline or authorization budget;
- emit run records or evidence documents;
- select a provider or perform provider fallback;
- write provider metadata or cost fields.

### 5.4 `RunLimits`: a wallet and a clock

Gateway execution may use one command-wide payment ceiling. Without shared
state, N Gateway-backed blocks with a requested ceiling could each authorize
the full caller-declared amount. This is the only reason for a cross-block run
object.

```python
@dataclass
class RunLimits:
    deadline: float
    cancellation: CancellationState
    max_price_wei: int | None = None
    allow_unpriced_gateway_spend: bool = False
    authorized_wei: int = 0
    unpriced_authorization_count: int = 0
```

Its inventory is closed. `RunLimits` may contain only:

- one absolute deadline;
- cancellation state;
- the optional Gateway-native maximum authorization; `None` means unlimited;
- the explicit launch-time permission to accept Gateway authorizations whose
  price is unknown;
- the cumulative priced authorization total, unpriced authorization count, and
  synchronization needed to update them.

It must never contain:

- workflow inputs, step outputs, or other domain data;
- provider credentials or SDK clients;
- application or capability policy;
- session, event, artifact, search, or evidence state;
- retry, fallback, pricing-conversion, or release-tier policy;
- arbitrary dependency-bag fields.

A change outside the closed inventory requires an explicit amendment to this
specification. Do not generalize this into a cross-provider cost framework.
For endpoint execution, `max_price_wei` is absent. For Gateway execution,
absence means unlimited SDK execution; account allowance and the run timeout
are outer backstops.

### 5.5 `LivepeerRuntime`

Exactly one `LivepeerRuntime` is created for a Roboflow workflow execution that
contains one or more Livepeer blocks and is injected through stock Roboflow
initialization parameters. No runtime is created for a native-only graph.

```python
class LivepeerRuntime(Protocol):
    provider: Literal["endpoint", "gateway_sdk"]
    limits: RunLimits

    async def execute(
        self,
        driver: CapabilityDriver,
        inputs: Mapping[str, Any],
    ) -> CapabilityResult: ...

    async def aclose(self) -> None: ...
```

The runtime:

- resolves the selected driver's provider binding;
- calls `prepare()` under the already-created deadline;
- supplies a provider-owned application client to the driver;
- attaches namespaced provider metadata to normalized domain data;
- owns credentials and provider resources privately;
- closes retained resources exactly once;
- is closed exactly once after Roboflow execution finishes or fails.

The runtime carries no workflow state. A block receives the same runtime as
other Livepeer blocks in the run, but blocks do not use it to communicate.

The runtime factory enforces provider configuration before Roboflow starts
provider work:

- `provider` is not required when the graph contains no Livepeer blocks;
- `provider=gateway_sdk` accepts an optional caller-declared positive integer
  `max_price_wei`; when present it is enforced exactly by default, and absence
  means unlimited SDK execution;
- `provider=gateway_sdk` accepts an explicit
  `allow_unpriced_gateway_spend` launch override. With a requested ceiling it
  keeps the shared authorizer and ceiling for known-price attempts, while
  unknown-price authorizations are permitted and counted outside that numeric
  ceiling;
- `provider=endpoint` has no Gateway authorization maximum;
- provider credentials and runtime options are never workflow inputs.

A normal Roboflow host may supply this runtime through the plugin's documented
initialization parameter or through one package-owned runtime factory. Blocks
must never construct providers themselves. If a Livepeer block is invoked
without a runtime, it fails immediately with one actionable
`livepeer_runtime_missing` error.

### 5.6 Provider transports

Provider transports own provider mechanics, not capability semantics.

The endpoint transport owns:

- endpoint configuration and credentials;
- endpoint request/session construction;
- provider-level errors and safe metadata;
- cleanup of endpoint resources.

The Gateway SDK transport owns:

- official SDK construction;
- application-filtered discovery;
- SDK-native candidate ordering, challenges, signer refresh, and retry behavior;
- every authorization through the one shared `RunLimits` counter;
- buffered and bounded streamed runner calls;
- retained SDK session, proxy/trickle, and Scope lifecycle primitives;
- feature detection and fail-closed compatibility errors for SDK surfaces that
  cannot honor the requested spend policy;
- exact-once cleanup;
- safe Gateway provider and native-cost metadata.

Interface profiles select a connection family. Capability drivers still own
the application request/response schema and any application-specific
WebSocket, stream, trickle, or media protocol. The transport may provide a
bounded lifecycle primitive, but it must not interpret those protocols. A
profile describing multipart input remains non-executable until the public SDK
exposes a multipart runner-call contract; the transport must not bypass SDK
payment handling with direct or private HTTP.

Neither transport may:

- compare task names, block types, model names, or known application IDs to
  select execution code;
- encode or normalize domain payloads;
- import task block or capability-driver modules;
- emit Roboflow outputs or run-recording artifacts;
- fall back to another provider.

The core provider set is exactly `endpoint` and `gateway_sdk`. Historical
`runner` behavior is not a third product provider. An already-running local
service may be exercised through a compatible endpoint configuration or a
test-only transport, but test transports, recorded providers, and testing-tier
semantics are not exposed in portable workflow JSON or the production provider
enum.

Installed driver bindings select the opaque application/protocol value before
transport execution. Binding factories are trusted installed code and are
never imported from network catalog data.

## 6. Execution Flow

```text
1. The CLI or host loads portable workflow JSON without rewriting it into a
   kit-specific graph representation.
2. Stock Roboflow validates the graph and typed block contracts.
3. If the graph contains no Livepeer blocks, the host executes it directly
   through stock Roboflow and returns its normal outputs. Steps 4 through 14 do
   not occur.
4. If the graph contains Livepeer blocks, the caller selects one Livepeer
   provider and may declare timeout/payment options.
5. The runtime factory validates the provider options. Gateway SDK execution
   fails closed before provider work only when a requested `max_price_wei`
   cannot be enforced by the installed SDK.
6. The factory creates one RunLimits and one LivepeerRuntime.
7. The host injects that runtime through documented stock Roboflow
   initialization parameters.
8. Stock and third-party blocks continue to execute normally and never receive
   or consult the Livepeer runtime.
9. When a Livepeer block runs, it resolves its installed driver.
10. LivepeerRuntime prepares the call under the shared deadline.
11. The selected provider transport creates an application client.
12. The driver executes, validates, and normalizes the concrete capability.
13. The block returns its declared Roboflow outputs and LivepeerRuntime closes
    exactly once after graph completion or failure.
14. If requested, an outer recorder observes the final run result.
```

Workflow JSON contains no budget, ledger, credential, SDK, provider-session,
testing-tier, or evidence fields. The same workflow can run again with a
different provider, deadline, or Gateway authorization without being edited.

## 7. Provider and Result Parity

A task block has one provider-neutral input/output contract. Endpoint and
Gateway execution may expose different namespaced provider metadata, but they
must return the same declared domain outputs.

```json
{
  "data": {
    "text": "...",
    "segments": []
  },
  "provider_metadata": {
    "provider": "gateway_sdk",
    "application": "...",
    "protocol": "...",
    "cost": {
      "native": {
        "authorized_wei": "...",
        "paid_wei": "unknown"
      },
      "usd": "unknown"
    }
  }
}
```

Domain output and provider metadata are composed as distinct immutable
namespaces. A driver cannot write provider lifecycle or cost data. A transport
cannot fabricate transcript, vision, completion, embedding, or other domain
data.

Direct commands such as `transcribe` and `analyze` are optional convenience
wrappers over the same drivers and runtime. They may not contain independent
provider or normalization implementations.

## 8. Static Validation and Authoring

`validate` is static and performs no network or provider construction. It must:

- parse through installed stock Roboflow;
- validate the graph, selectors, and typed block inputs;
- validate portability rules that are actually part of the public workflow
  contract;
- report missing installed blocks or driver bindings;
- apply Livepeer-specific portability rules only to Livepeer blocks;
- leave stock and third-party block semantics to the installed Roboflow host;
- never require credentials, provider selection, a budget, or a timeout.

Every workflow advertised by `list`, included in the skill, or shipped as a
golden must pass `build -> validate` in a clean installation.

`run --workflow` executes any graph accepted by the installed stock Roboflow
environment. It must not have a kit-specific task allowlist or denylist. A
native-only graph requires no Livepeer flags and must not call the Livepeer
runtime factory. Packs resolve to workflow JSON plus optional default inputs
and then use this same execution path. A pack must not select another runtime.

## 9. Optional Applications and Run Recording

Events, artifacts, status files, and search can be useful, but they are not the
execution substrate.

If retained, run recording must be an outer observer with these rules:

- disabled by default for ordinary library execution;
- observes inputs, terminal outputs, and safe provider metadata only;
- does not influence graph control flow or block results;
- does not own provider resources or cancellation;
- does not require pack-specific artifact declarations;
- does not add fields to portable workflow JSON;
- may fail independently only when the caller explicitly requests recording as
  a required operation.

Product applications such as Auto-Clipper may build additional local media and
publishing behavior around a completed workflow. They must not be the default
runtime for arbitrary authored graphs. If they remain in this distribution,
they are examples or application packages layered above the core executor.

Live A/V coordination has the same disposition. Source lifecycle, audio taps,
cross-modal clocks, and long-lived session control may exist in an explicitly
optional live-media application package above the core. That package may call
stock Roboflow and consume Livepeer block outputs, but the core must not import
it, auto-select it, or route `run --workflow` through it. Generalizing that
application into reusable live support is deferred until concrete applications
demonstrate a smaller shared contract.

## 10. Migration Plan

The migration is divided into phases. Each phase is one agent-sized work
packet ending in explicit acceptance criteria. A phase is complete only when
every one of its criteria passes on a clean installation, enforced by
permanent tests or by the structural checks named in the criterion, landed in
the same change as the implementation. No separate gate runner or evidence
artifact is used. Phases 1 through 4 are strictly sequential. Phases 5 and 6
may run in parallel after Phase 4. Phase 7 requires every earlier phase, Phase
8 requires the finished CLI surface, Phase 9 follows Phase 8, and Phase 10
follows Phase 9. This phase list is the only progress tracking; these
migration phases are unrelated to the historical `gates/phase-N` ladder,
which stays frozen.

Standing rules for Phases 9 and 10:

- Land each phase in one commit and record that commit hash in the map.
- After Phase 9, the full offline suite must be green with no
  pre-existing-failure carve-out.
- Reviewers must verify acceptance tests assert the criterion semantics, not
  the current code shape.

### Phase 0 — Align direction and preserve history (complete)

- Preserve the dirty tree with one immutable archival baseline.
  Done: baseline commits `47f9da8..0ac9707` on `main`.
- Create Decision 021 as the one short authorizing convergence decision,
  superseding the executor/session/provider clauses of Decisions 004, 005,
  007, 010 through 012, and 020.
  Done: `decisions/021-runtime-convergence.md`.
- Amend the roadmap, product overview/specification, `AGENTS.md`, and
  `CLAUDE.md` to the Section 2 product boundary.
  Done: supersession banners and rewritten instructions, commit `c672867`.
- Standing rules for the remaining phases: freeze new phase gates, evidence
  schemas, recorded-provider modes, and application recipes; preserve genuine
  external spend, settlement, and credential-safety evidence as immutable
  history.

### Phase 1 — Generic executor and native passthrough

Scope:

- Introduce one thin stock-Roboflow workflow executor behind `run --workflow`.
- Load portable workflow JSON without rewriting it into a kit-specific graph
  representation.
- Delegate native-only graphs directly to stock Roboflow with no Livepeer
  state, factory call, provider flags, or kit-specific allowlist/denylist.
- Remove the one-block text-completion admission profile from execution.
- Return normal Roboflow outputs before any optional recording layer.

Acceptance criteria:

1. A representative native-only workflow (stock blocks only) executes through
   `run --workflow` with no `--provider`, budget, or timeout flags, exits 0,
   and returns its declared outputs in exactly one `livepeer.cli.v1`
   envelope.
2. A test instruments the Livepeer runtime factory and asserts it is never
   invoked for a native-only graph.
3. The same native-only workflow produces equivalent declared outputs with
   the Livepeer plugin loaded and not loaded (plugin-transparency test).
4. The one-block admission rule is gone: a multi-block graph accepted by the
   installed stock Roboflow environment executes through `run --workflow`,
   and no `workflow_profile_not_admitted` code path remains in execution.

### Phase 2 — `RunLimits`, `LivepeerRuntime`, and the text driver

This phase completes the vertical execution spine and is the risk
concentrator: it is where the design meets stock Roboflow initialization
mechanics. If those mechanics cannot support conditional injection as
specified, amend this specification before any later phase proceeds.

Scope:

- Implement `RunLimits` (Section 5.4, closed inventory) and `LivepeerRuntime`
  (Section 5.5) with one package-owned runtime factory.
- Inject the runtime through documented stock Roboflow initialization
  parameters only when the graph contains Livepeer blocks; inject once,
  close once.
- Enforce at the factory boundary that a supplied `gateway_sdk`
  `max_price_wei` is positive; absence means unlimited.
- Move chat payload construction and response normalization into an
  OpenAI-compatible text-completion driver; bind the existing
  text-completion block to it.
- Implement only the minimum accurate manifests needed for the blocks this
  phase uses.

Acceptance criteria:

1. One ordinary graph containing at least one stock block and two Livepeer
   text-completion blocks executes through the stock engine; a test asserts
   normal selector propagation between a stock block and a Livepeer block and
   that the graph returns its declared outputs.
2. `run --workflow --provider gateway_sdk` without `--max-price-wei` runs
   unlimited.
3. Both Livepeer blocks draw on one `RunLimits`: with a declared maximum
   below their combined cost, the first authorization succeeds and the next
   over-budget authorization is rejected before signer I/O; cumulative
   authorization never exceeds the declared maximum, including under
   concurrent block execution.
4. `LivepeerRuntime.aclose()` is observed exactly once on each of: success,
   block failure, timeout, and cancellation.
5. A Livepeer block invoked without an injected runtime fails with
   `livepeer_runtime_missing` before any provider work.
6. A structural test asserts `RunLimits` declares exactly the Section 5.4
   fields and no others.
7. The mixed workflow JSON contains no provider, budget, credential, or
   session fields, and the identical file re-runs under a different budget
   and timeout without modification.

### Phase 3 — Transcription driver and transport cleanup

Scope:

- Move PCM preparation and the realtime WebSocket transcription protocol into
  an audio-transcription driver; bind the audio transcription block to it.
- Define the minimal driver and application-client interfaces required by the
  existing text and transcription protocols; add primitives only when one of
  these two concrete implementations requires them.
- Remove task/application switches, capability-module imports, and domain
  protocol code from the Gateway SDK transport.
- Remove process-global or private-SDK monkeypatching; use official public
  SDK behavior or fail clearly when a required primitive does not exist.

Acceptance criteria:

1. The transcription block executes through its driver over the shared
   runtime inside a mixed graph with the text block, drawing on the same
   `RunLimits`.
2. A structural check (test or lint named in the change) asserts the Gateway
   SDK transport modules contain no comparison against task names, block
   types, model names, or known application IDs, and import no capability
   driver or block modules.
3. PCM conversion, WebSocket framing, and transcript validation exist only in
   the audio driver; the transport's persistent-transcription method and its
   task-conditional payload/timeout helpers are deleted.
4. A test asserts the official SDK module is unmodified after runtime
   construction (no replaced classes or private functions); a missing
   required SDK primitive produces a distinct actionable error instead of a
   patch.
5. A synthetic third driver registered only in tests executes through the
   runtime with zero edits to runtime or transport code.

### Phase 4 — Endpoint parity

Scope:

- Route endpoint execution through the same capability drivers and
  normalized outputs.
- Compose domain output and namespaced provider metadata per Section 7 for
  both providers.

Acceptance criteria:

1. The same mixed workflow runs through `endpoint` and `gateway_sdk` with
   unchanged block inputs; representative success cases produce identical
   domain output schemas, differing only inside `provider_metadata`.
2. A test asserts a driver cannot set provider lifecycle or cost fields and a
   transport cannot set domain fields (composition rejects or ignores the
   attempt).
3. Representative failure cases (missing credentials, malformed domain
   result) report the same layer-attributed safe codes on both providers.

### Phase 5 — Authoring surface

May run in parallel with Phase 6 after Phase 4.

Scope:

- Add installed `blocks` and `describe-block` JSON commands generated from
  the actual installed Roboflow registry, block manifests, and Livepeer
  bindings (Section 5.2).
- Repair static validation: Livepeer portability rules apply only to Livepeer
  blocks, and no credentials, provider, budget, or timeout is ever required.
- Choose one block discriminator convention and migrate aliases explicitly.

Acceptance criteria:

1. `blocks --json` lists every installed block the stock registry exposes;
   `describe-block` returns the exact discriminator, purpose, typed input
   schema with defaults, and typed output schema for any listed block.
2. Livepeer blocks additionally report capability/driver identifier,
   supported providers, and per-provider executability with an actionable
   reason when not executable; stock and third-party blocks are never marked
   as Livepeer capabilities.
3. A test registers a synthetic block and finds it in the catalog without any
   catalog-specific edit, proving the catalog is generated, not maintained.
4. Every advertised golden completes `build -> validate` on a clean
   installation with no credentials, provider, budget, or timeout.
5. A native graph declaring an input named `session_id` validates
   successfully; Livepeer portability rules fire only on Livepeer blocks.
6. Exactly one discriminator convention is documented and produced by the
   catalog; any retained alias is listed as an explicit deprecated alias of
   its canonical form.

### Phase 6 — Construction and convenience consolidation

May run in parallel with Phase 5 after Phase 4.

Scope:

- Keep exactly one runtime/provider construction location; delete
  block-local, CLI-local, and adapter-local provider constructors.
- Make `transcribe` and `analyze` convenience wrappers over the installed
  block drivers and shared runtime.
- Make missing provider configuration and missing driver compatibility
  distinct actionable errors.

Acceptance criteria:

1. A structural check (test or lint named in the change) asserts exactly one
   provider/runtime construction location in the package; the block-local,
   CLI-local, and adapter-local constructors are deleted, not deprecated.
2. For representative success and failure cases, `transcribe` and `analyze`
   produce capability results and safe codes equivalent to an authored
   workflow using the same block and driver.
3. Missing provider configuration and missing driver compatibility fail with
   two distinct actionable safe codes.

### Phase 7 — Deletion sweep

Requires all earlier phases.

Scope:

- Delete or reduce `finite_workflow.py` to the Phase 1 executor; no canary
  profile remains.
- Remove `SessionRuntime` from the core `run` path; packs resolve to workflow
  JSON plus optional default inputs on the one executor and select no other
  runtime.
- Remove pack-id and recipe-name branches from generic CLI/runtime modules;
  remove the recipe registry unless it becomes a separately owned, externally
  installable application extension.
- Remove legacy source/capture/session blocks from default `load_blocks()`;
  place genuinely required compatibility blocks in an explicitly named
  compatibility plugin.
- Remove `runner` from the production provider enum and the normal CLI/skill
  path; retain only ordinary endpoint configuration or test-private
  substitutes.
- Remove recorded product providers that are not small test fixtures,
  duplicated clients, and dead framework modules.
- Remove `testing_tier`, `t2_eligible`, phase, gate, and evidence vocabulary
  from public CLI and block results.

Acceptance criteria:

1. No canary admission profile or kit-specific task allowlist/denylist
   remains in execution; a shipped pack resolves to workflow JSON plus
   default inputs and runs through the one Phase 1 executor (test).
2. A structural check asserts core workflow/runtime/CLI modules contain no
   pack-id or recipe-name branches and do not import `SessionRuntime`,
   recipe, or application-package modules.
3. Default `load_blocks()` registers only task/capability blocks; legacy
   source/capture/session blocks are absent from the default registration
   (present, if at all, only in an explicitly named compatibility plugin
   that is not loaded by default).
4. `runner` is absent from the provider enum, CLI help, and skill; recorded
   product providers exist only as small test fixtures.
5. An output-scan test asserts public CLI and block results contain no
   `testing_tier`, `t2_eligible`, phase, gate, or evidence fields.
6. The full offline suite is green with the deletions in place, and the net
   core runtime/provider LOC change since the Phase 0 baseline is negative.

### Phase 8 — Skill rewrite

Requires the finished CLI surface.

Scope:

- Rewrite the skill around the happy path:

```text
blocks -> author/build -> validate -> run -> read outputs
```

- For native-only graphs the flow contains no provider setup. When a graph
  uses Livepeer blocks, provider guidance explains only that endpoint uses
  configured API access and Gateway SDK additionally requires a native
  authorization maximum, described with the timeout in no more than two
  sentences.
- Remove ledger, tier, milestone, and decision vocabulary from the skill and
  its references; the CLI is the block catalog, not a hand-maintained list.

Acceptance criteria:

1. The skill's primary path uses at most `blocks`, authoring or `build`,
   `validate`, and `run` before reading outputs, and a clean-installed agent
   following only the skill completes discover -> author -> validate -> run
   for a mixed workflow.
2. Native-only guidance contains no provider setup; Livepeer provider
   guidance covers endpoint access and the Gateway authorization maximum
   plus timeout in at most two sentences.
3. The skill and its references contain no ledger, signer, tier, gate,
   milestone, or decision vocabulary and no hand-maintained block catalog;
   every command they show exists in the shipped CLI and its documented
   output matches actual output.

### Phase 9 — Acceptance integrity and drift cleanup

Scope:

- Fix shaped tests so they assert the specification rather than current code
  shape: invert the `tests/test_runtime_convergence_phase3.py` adapter scan so
  `TEXT_COMPLETION_TASK` and `from .text_completion import` are forbidden in
  `capabilities/adapters.py` by absolute-path whole-module scan; rework the
  Phase 4 parity test so endpoint uses the real endpoint transport and
  Gateway uses the real Gateway client path against a fake SDK; widen the
  Phase 6 single-construction-site check to catch
  `LivepeerModulesProvider.from_env` construction and raw `urllib` or HTTP
  client construction inside blocks, then route those sites through the one
  factory or delete them.
- Resolve the storyboard block drift: either give it a proper driver and
  transport binding like other blocks or remove it from default
  `load_blocks()` until it has one; fix its dual `Literal` discriminator
  either way.
- Give `create_livepeer_runtime` a real extension seam through an
  application-client or driver registration parameter, and change the
  synthetic-third-driver test to use the shipped factory instead of
  `LivepeerRuntime.__init__` directly.
- Restore actionable safe codes and secret-redacted messages for unexpected
  CLI exceptions instead of collapsing them to `command_failed`; fix or retire
  the `test_phase3_gate` orientation marker.
- Delete dead evidence scripts that import deleted symbols:
  `scripts/run_phase2_live_evidence.py`, `scripts/run_phase3_cli_evidence.py`,
  `scripts/run_phase4_blind_evaluator.py`,
  `scripts/run_phase4_auto_clipper_evidence.py`, and
  `scripts/run_meeting_memory_live_runner_e2e.py`; delete
  `gates/gateway-sdk-primary/run_m4.py`; remove empty
  `livepeer_roboflow/auto_clipper/` and `skills/livepeer-auto-clipper/`
  directories; delete dead `_run_contract` code from `cli.py`. Historical
  gates stay frozen; broken-importing ones go.
- Remove legacy `hasattr(runtime, "execute")` and `_legacy_direct_enabled`
  dual-path branching inside `text_completion.py`, `image_blocks.py`, and
  `block.py`; blocks take an injected runtime only. Remove residual runner
  acceptance in `ingest/audio.py`, `registry` provider emission of
  `("runner",)`, and the `runner_url` leak in doctor output.

Acceptance criteria:

1. `capabilities/adapters.py` contains no remaining text-completion domain
   encoding; a whole-module structural test scans the file by absolute path
   and treats `TEXT_COMPLETION_TASK` and `from .text_completion import` as
   forbidden.
2. The Phase 4 parity tests exercise the real endpoint transport on the
   endpoint side and the real Gateway client path on the Gateway side against
   a fake SDK; they no longer prove parity with a single fake class labeled
   endpoint versus Gateway.
3. The single-construction-site structural check catches
   `LivepeerModulesProvider.from_env` calls from `cli.py`, `image_blocks.py`,
   and `runtime.py`, plus raw `urllib` or HTTP client construction inside
   blocks; the check passes because those construction sites are routed
   through the one factory or deleted.
4. The storyboard block is either default-registered with a proper driver and
   transport binding, or absent from default `load_blocks()` until it has one;
   its discriminator is no longer dual-`Literal`.
5. `create_livepeer_runtime` exposes an application-client or driver
   registration parameter, and the synthetic third driver test reaches it
   through the shipped factory without calling `LivepeerRuntime.__init__`
   directly.
6. Unexpected CLI failures surface distinct actionable safe codes with
   secret-redacted messages; the four `test_cli_phase3` regressions pass
   legitimately, and the `test_phase3_gate` orientation marker is fixed or
   retired.
7. The named dead evidence scripts, broken historical gate runner, empty
   auto-clipper directories, and `cli.py` `_run_contract` dead code are gone;
   retained historical gates do not import deleted product symbols.
8. Text, image, and generic Livepeer blocks contain no legacy direct-runtime
   dual path; blocks require the injected runtime. Runner acceptance in
   `ingest/audio.py`, `registry` provider emission, and doctor output is gone.
9. The full offline suite is green with zero carve-outs; structural tests pass
   against specification semantics, and the suite includes a widened output
   scan covering doctor, transcribe, analyze, search, build, and eject.

### Phase 10 — Gateway spend integration (SDK feature detection)

Context: the local `livepeer-python-gateway` clone branch
`feat/caller-spend-ceilings` at commit `859eeed` adds `max_price` on
`call_runner`, `reserve_session`, and `start_scope`, plus a
`payment_authorizer` async callable with `PaymentAttempt`,
`PriceCeilingExceeded`, and `PaymentNotAuthorized` semantics. Because that API
may change during upstream review, integration must use feature detection, not
version pinning.

Scope:

- Keep `pyproject.toml` declared dependency at `livepeer-gateway>=1.0,<2`.
- At runtime-factory construction, use `inspect.signature` on
  `call_runner` and `reserve_session` to detect whether the installed SDK
  exposes `max_price` and `payment_authorizer`.
- When spend controls are detected, replace the three Gateway stubs in
  `runtime.py` with real implementations that pass the run per-unit ceiling as
  `max_price` and wire one shared authorizer per run. The authorizer is an
  async function calling `RunLimits.authorize(attempt.max_price_wei)` and
  refuses `None` `max_price_wei` fail-closed.
- Map `PriceCeilingExceeded` and `PaymentNotAuthorized` to distinct
  actionable kit safe codes, and mark Gateway bindings `executable: true` in
  the catalog when the required SDK capabilities are detected.
- When the required capabilities are not detected, keep fail-closed stubs and
  `executable: false`, but report reason
  `sdk_spend_controls_unavailable` with an actionable message naming the
  required SDK capability.
- Add offline-only tests: a fake SDK with the new signature proves the
  detection-on path, and a fake SDK with the stock 1.0 signature proves the
  detection-off path. Real-SDK verification may install
  `/home/mav/repos/livepeer/livepeer-python-gateway` editable inside the test
  virtual environment only; do not change the kit dependency to an unreleased
  ref and do not make paid or network calls.
- Write `decisions/022-sdk-upstream-spend-ceilings.md` in the format of
  Decision 021. Its chosen strategy is upstream SDK spend controls plus
  feature-detected integration, fail-closed behavior on older SDKs; it
  supersedes nothing and adds no process.

Acceptance criteria:

1. Runtime construction detects `max_price` and `payment_authorizer` support
   by inspecting `call_runner` and `reserve_session` signatures, while
   `pyproject.toml` remains at `livepeer-gateway>=1.0,<2`.
2. With the branch SDK capabilities detected, a mixed workflow's two Gateway
   blocks share one `RunLimits` ceiling end-to-end against fake signer
   fixtures; the per-unit ceiling is passed as `max_price`, both blocks use
   one shared authorizer, and an over-budget tick is refused before signer I/O.
3. Retained Gateway sessions close exactly once when authorization is refused.
4. `PriceCeilingExceeded` and `PaymentNotAuthorized` map to distinct
   actionable kit safe codes.
5. Gateway catalog bindings report `executable: true` only when the required
   SDK spend-control capabilities are detected.
6. With stock SDK 1.0 signatures, Gateway behavior is byte-identical to today
   except for the new `sdk_spend_controls_unavailable` reason code and
   actionable message naming the missing SDK capability.
7. The offline tests cover detection-on and detection-off paths with fake SDKs;
   any editable install of the local SDK branch is confined to the test
   virtual environment, and no paid or network calls occur.
8. `decisions/022-sdk-upstream-spend-ceilings.md` exists, follows the Decision
   021 one-page format, records the chosen feature-detected upstream spend
   control strategy, supersedes nothing, and adds no process.
9. The full suite is green under both the branch SDK installation and stock
   1.0 installation; Phase 10 is landed in one commit.

### Phase 11 — Optional spend ceiling, unlimited default

Context: the product decision will be recorded later by the implementation
commit as `decisions/023-optional-spend-ceiling.md`: the wei ceiling is a
caller option, not a prerequisite. Gateway execution without a ceiling is the
default and must work on stock `livepeer-gateway` 1.0; no spend-control hooks
are used when nothing is enforced. Account allowance and run timeout remain
outer backstops.

Scope:

- CLI/factory: make `--max-price-wei` optional for
  `provider=gateway_sdk`. Absence maps to
  `RunLimits.max_price_wei=None`, meaning unlimited. The authorizer approves
  every tick but still accumulates `authorized_wei` when an attempt exposes
  it, so results keep honest cost observability. Remove the old
  missing-ceiling rejection and update M5-era required-budget tests.
- Decouple executability from spend controls: on stock SDK 1.0, Gateway text
  and audio report `executable: true`; image remains
  `gateway_image_payload_unsupported`. Spend-controls detection gates only the
  ceiling option. Stock-shaped Gateway clients call the SDK without
  `max_price` or `payment_authorizer` when no ceiling is set; SDKs exposing
  spend hooks may receive `payment_authorizer` without `max_price` in
  unlimited mode so exposed wei ticks remain observable. A requested ceiling
  uses both `max_price` and `payment_authorizer` when the SDK supports them.
- Safety: a requested ceiling that cannot be enforced must never be silently
  dropped. If `--max-price-wei` is set and the installed SDK lacks spend
  controls, fail closed before provider work with
  `sdk_spend_controls_unavailable`.
- Update normative spec Sections 5.4, 5.5, and 6 and Overall Acceptance
  Criteria wording from Gateway requiring a positive `max_price_wei` to the
  requested ceiling being enforced exactly; absence means unlimited. Update
  the kit `AGENTS.md` Safety section and skill provider guidance, still in no
  more than two sentences: endpoint needs configured API access; Gateway
  optionally accepts `--max-price-wei` to hard-cap spend.

Acceptance criteria:

1. With stock SDK 1.0, `blocks --json` reports Gateway
   `executable: true` for text and audio; a Gateway run without
   `--max-price-wei` constructs the runtime, reaches the SDK call path against
   a fake stock-shaped SDK, and passes no spend-control kwargs.
2. With stock SDK 1.0 and `--max-price-wei`, execution fails closed with
   `sdk_spend_controls_unavailable` before provider work.
3. With the branch SDK and `--max-price-wei`, Phase 10 enforcement is
   unchanged: blocks use the shared ledger and an over-budget tick is refused
   before signer I/O.
4. With the branch SDK and no `--max-price-wei`, execution proceeds unlimited;
   `payment_authorizer` may be passed without `max_price` so exposed wei
   attempts are observed, zero-wei attempts are approved, and
   `authorized_wei` appears in provider metadata.
5. The full suite is green under stock and branch SDK installations; Decision
   023 exists; spec, `AGENTS.md`, and skill wording are updated in the same
   commit.

### Phase 12 — Live agent-experience validation (REAL SPEND; needs human)

Purpose: prove the actual product loop with a blind fresh agent using only
the installed skill and CLI to author and run a multi-step Roboflow workflow
via the Gateway backend, then improve the product from that experience. Hard
human prerequisites before live work: the user must provision signer
credentials into the kit `.env` (`LIVEPEER_GATEWAY_TOKEN`, never
print/echo/commit) and give explicit written approval for real spend with an
approximate budget. Do not proceed live without both. Use read-only discovery
first to verify the orchestrator advertises the realtime transcription
application; if none is advertised, report the blocker instead of faking the
path.

Scope:

- Workload design offline: define a portable multi-step workflow with Gateway
  audio transcription of a provided recording, a step that selects an
  interesting transcript segment (`livepeer_text_completion@v1` ranking is
  acceptable), a trim of the source media segment, and at least one more
  meaningful caption or summary output. First investigate installed stock
  Roboflow blocks for selection and trim; if no media-trim block exists, add a
  small task-named local trim block to the plugin using the block -> driver
  pattern, local execution, and no provider, rather than scripts. Report
  findings.
- Blind agent run 1 live: launch a fresh agent with only the installed plugin,
  skill, and task brief. It discovers blocks, authors, validates, and runs
  with `provider=gateway_sdk`. Per Phase 11, run once without a ceiling and
  once with generous `--max-price-wei` if the branch SDK is installed; stock
  SDK runs no-ceiling only. Capture the full experience report in
  `docs/agent-experience-report-1.md`; use plain Markdown only, with no new
  evidence schema.
- Triage/improve: the tech lead triages the report. Implement
  product-serving improvements; reject scaffolding and record rejected items
  with one-line rationale in `docs/deferred-findings.md`.
- Blind agent run 2 live: a second fresh agent repeats the task with no
  memory of run 1. `docs/agent-experience-report-2.md` plus a short diff
  summary completes the phase.

Acceptance criteria:

1. Both live runs complete the full authored workflow via
   `provider=gateway_sdk` with genuine transcription output and a real trimmed
   media artifact; metadata shows honest cost and authorization information.
2. Both agents are genuinely blind.
3. Improvement commit(s) between runs trace to report-1 items; report 2 shows
   friction addressed or explains why not.
4. No credentials appear in commits, reports, or logs; spend stays within the
   user-approved budget; no new gates or evidence schemas are added; only the
   two reports and deferred-findings updates are added as artifacts.
5. Phase commits are recorded in the map.

## 11. Overall Acceptance Criteria

### Agent usability

- A clean-installed blind agent can discover exact block schemas without
  reading repository source.
- Every advertised golden completes `build -> validate` with no credentials,
  provider, budget, or timeout.
- The skill's primary path uses at most `blocks`, `build` or authoring,
  `validate`, and `run` before reading outputs.
- Workflow JSON is provider-neutral and contains no runtime internals.

### General Roboflow execution

- A representative native-only workflow produces equivalent declared outputs
  with the Livepeer plugin absent and present.
- Native-only validation and execution require no provider, Livepeer
  credentials, budget, timeout, runtime factory call, or kit-specific
  allowlist/denylist.
- Stock and third-party blocks retain their installed Roboflow schemas and
  semantics; plugin loading only adds Livepeer block registrations.
- One ordinary workflow contains at least one stock Roboflow block and two
  Livepeer blocks with normal selector/output propagation.
- That workflow executes through the stock engine, not a pack/session/recipe
  alternative.
- The same workflow runs through endpoint and Gateway SDK without changing its
  declared block inputs or domain outputs.
- A plain Roboflow host either supplies the documented runtime dependency or
  receives `livepeer_runtime_missing` before provider work.

### Extensibility

- Adding a representative third capability changes only its block, driver, and
  installed binding/catalog declaration.
- The addition requires no change to CLI dispatch, generic workflow execution,
  `LivepeerRuntime`, endpoint transport, or Gateway SDK transport.
- There is exactly one provider/runtime construction location.
- Provider transports contain no task, block, model, or known-application
  execution branches.

### Spend, timeout, and cleanup

- `provider=gateway_sdk` without a caller-declared `max_price_wei` runs
  unlimited; account allowance and timeout remain outer backstops.
- Two Gateway-backed blocks with a requested ceiling share one maximum and
  cannot cumulatively authorize more than the caller declared.
- The next authorization that would exceed the requested maximum fails before
  signer I/O.
- The one deadline covers preparation, discovery, application work, and cleanup.
- Cancellation reaches in-flight provider work.
- Retained resources and `LivepeerRuntime` close exactly once on success,
  domain failure, provider failure, timeout, budget exhaustion, and cancellation.
- `RunLimits` contains no fields outside Section 5.4.

### Result and error integrity

- Endpoint and Gateway implementations produce the same task block domain
  schema for representative success cases.
- Driver data cannot overwrite provider metadata, and provider code cannot
  fabricate domain output.
- Missing runtime, missing credentials, unsupported provider binding, malformed
  domain result, provider failure, timeout, and budget exhaustion have distinct
  actionable safe codes.
- JSON commands emit exactly one valid `livepeer.cli.v1` envelope.

### Convergence and proportionality

- The implementation deletes more core runtime/provider product LOC than it
  adds.
- No new cumulative phase gate, evidence schema, blind-evaluator harness, or
  recorded production mode is added for this refactor.
- Permanent tests cover the public authoring path, one single-shot driver, one
  persistent driver, the shared authorization maximum, timeout/cancellation,
  exact-once cleanup, and adding a driver without provider edits.
- Clean wheel/plugin installation and installed-stock Roboflow execution pass.
- Old canary, pack-runtime, duplicated-provider, and default legacy-block paths
  are absent rather than retained behind another compatibility branch.
- The production provider surface contains only `endpoint` and `gateway_sdk`;
  `runner`, recorded providers, and testing-tier semantics are absent.
- Core workflow/runtime modules do not import optional live-session or
  application-package modules.

## 12. Explicit Non-Goals

- Reimplementing Roboflow graph state, scheduling, selectors, or data flow.
- Wrapping or constraining native-only Roboflow execution with Livepeer runtime
  machinery.
- Building a general session, event, artifact, search, or evidence platform.
- Making application-specific live A/V session coordination part of the
  generic workflow executor. Bounded SDK lifecycle primitives may be exposed
  to an installed capability driver or optional application package.
- Designing protocols for capabilities that have no concrete implementation.
- Inferring application protocols or models from names.
- Embedding provider choice, credentials, budgets, or payment state in workflow
  JSON.
- Building a unified USD or cross-provider accounting framework.
- Adding provider fallback.
- Maintaining `runner` as a third public production provider.
- Making workflow packs or direct CLI verbs alternate execution products.
- Preserving every historical block or CLI behavior in the default surface.
- Treating release-tier evidence as part of normal block output.

## 13. Completion Definition

Convergence is complete when a clean-installed agent can discover installed
Roboflow blocks and run a native-only graph without any Livepeer setup. The
same agent can then author a mixed stock/Livepeer Roboflow workflow, statically
validate it, and run the unchanged graph through endpoint or Gateway SDK using
one provider-neutral runtime used only by the Livepeer blocks.

Text completion and realtime transcription must both use installed capability
drivers over that runtime. The mixed workflow must share one Gateway
authorization maximum and deadline. Adding a representative third driver must
require no generic runtime, transport, or CLI dispatch change.

The old one-block executor, pack-specific core runtime, public `runner`
provider, duplicated provider construction, and default legacy block surface
must be removed or explicitly quarantined outside the core product. Optional
run recording and live-media application packages may remain only outside the
core and must not affect normal Roboflow execution.
