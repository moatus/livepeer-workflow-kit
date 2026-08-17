# Livepeer Roboflow Runtime Convergence Specification

Status: Proposed  
Supersedes: the Gateway-SDK-only block-runtime refactor draft  
Related decisions: Decision 015 — Proportional Rigor and Decision 020 — SDK
Parity and Agent Spend Autonomy  
Required authorizing decision: Decision 021 — Runtime Convergence (to be
created before implementation)  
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
workflow + inputs [+ Livepeer runtime options when required]
  -> standard Roboflow outputs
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

Gateway execution needs one command-wide payment ceiling. Without shared state,
N Gateway-backed blocks could each authorize the full caller-declared amount.
This is the only reason for a cross-block run object.

```python
@dataclass
class RunLimits:
    deadline: float
    cancellation: CancellationState
    max_price_wei: int | None = None
    authorized_wei: int = 0
```

Its inventory is closed. `RunLimits` may contain only:

- one absolute deadline;
- cancellation state;
- the optional Gateway-native maximum authorization;
- the cumulative authorization counter and synchronization needed to update it.

It must never contain:

- workflow inputs, step outputs, or other domain data;
- provider credentials or SDK clients;
- application or capability policy;
- session, event, artifact, search, or evidence state;
- retry, fallback, pricing-conversion, or release-tier policy;
- arbitrary dependency-bag fields.

A change outside the closed inventory requires an explicit amendment to this
specification. Do not generalize this into a cross-provider cost framework.
For endpoint execution, `max_price_wei` is absent and only the deadline and
cancellation behavior apply.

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
- `provider=gateway_sdk` requires a caller-declared positive integer
  `max_price_wei`; absence never means unlimited spend;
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
- single-shot calls and retained SDK session lifecycle;
- exact-once cleanup;
- safe Gateway provider and native-cost metadata.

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
   provider and declares timeout/payment options.
5. The runtime factory validates the provider options. Gateway SDK execution
   fails closed before graph execution when `max_price_wei` is absent.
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

### Step 0 — Align direction and preserve history

- Preserve the current dirty tree with one immutable archival commit, bundle,
  or equivalent snapshot before structural edits. Do not block convergence on
  retroactively polishing the historical tree into a review narrative.
- Create Decision 021 as the one short authorizing convergence decision. It
  adopts Section 2, amends the roadmap, and marks the executor/session/provider
  clauses of Decisions 004, 005, 007, 010 through 012, and 020 superseded. It
  adds no gate, evidence schema, or review ladder.
- Amend the roadmap, product overview/specification, `AGENTS.md`, and
  `CLAUDE.md` to use the product boundary in Section 2.
- Freeze new phase gates, evidence schemas, recorded-provider modes, and
  application recipes during convergence.
- Preserve genuine external spend, settlement, and credential-safety evidence;
  archive other milestone ceremony away from the core development path.

### Step 1 — Prove the vertical execution spine

- Implement only the minimum accurate manifests needed for two Livepeer blocks.
- Run one ordinary graph containing a stock block and those two Livepeer blocks
  through stock Roboflow with normal selector propagation.
- Create the minimum generic executor, conditional runtime injection, shared
  limits, drivers, and transport wiring needed for that graph; do not preserve
  one-block admission assumptions.
- Prove native-only passthrough and the mixed graph before polishing the full
  catalog or migrating every capability.

### Step 2 — Make execution generally Roboflow-native

- Introduce one thin stock-Roboflow workflow executor.
- Delegate native-only graphs directly without constructing Livepeer state.
- Create/inject dependencies through documented Roboflow initialization
  parameters only for graphs containing Livepeer blocks.
- Remove the hard-coded text-completion graph profile.
- Make pack invocation resolve into this same executor.
- Return normal Roboflow outputs before any optional recording layer.

### Step 3 — Complete the authoring surface

- Add installed `blocks` and `describe-block` JSON commands for the installed
  Roboflow environment.
- Generate their results from actual registered block manifests and bindings.
- Repair static validation so every advertised golden passes without run-time
  provider options and native blocks receive no kit-specific restrictions.
- Choose one block discriminator convention and migrate aliases explicitly.

### Step 4 — Converge `RunLimits`, drivers, and provider transports

- Create one `RunLimits` before preparation or provider work begins in a mixed
  graph.
- Create one `LivepeerRuntime` per graph execution containing Livepeer blocks.
- Inject it once and close it once.
- Ensure concurrent Livepeer blocks share the Gateway authorization counter and
  deadline safely.
- Keep the closed inventory in Section 5.4 mechanically enforced.
- Define the minimal driver and application-client interfaces required by the
  existing text and transcription protocols.
- Move text payload/result behavior into a text-completion driver.
- Move PCM preparation and realtime transcription protocol behavior into an
  audio-transcription driver.
- Remove task/application switches and domain imports from Gateway transport.
- Route endpoint execution through the same drivers and normalized outputs.
- Remove process-global or private-SDK monkeypatching; use official public SDK
  behavior or fail clearly when a required primitive does not exist.
- Require the positive Gateway authorization maximum at the runtime-factory
  boundary.

### Step 5 — Consolidate construction and convenience commands

- Keep one runtime/provider factory.
- Delete block-local, CLI-local, and adapter-local provider constructors.
- Make `transcribe` and `analyze` wrappers over the installed block drivers.
- Make missing provider configuration and missing driver compatibility distinct
  actionable errors.

### Step 6 — Remove superseded architecture

- Delete or reduce `finite_workflow.py` to the new generic executor; no canary
  profile remains.
- Remove `SessionRuntime` from the core `run` path.
- Remove pack-id and recipe-name branches from generic CLI/runtime modules.
- Remove the decorative recipe registry unless it becomes a separately owned,
  externally installable application extension.
- Remove legacy source/capture/session blocks from default `load_blocks()`;
  place genuinely required compatibility blocks in an explicitly named
  compatibility plugin.
- Remove direct provider implementations, duplicated clients, dead framework
  modules, and recorded product providers that are not small test fixtures.
- Remove `runner` from the production provider enum and normal CLI/skill path;
  retain only ordinary endpoint configuration or test-private substitutes.
- Remove `testing_tier`, `t2_eligible`, phase, gate, and evidence vocabulary
  from public CLI and block results.

### Step 7 — Rewrite the skill around the happy path

The main skill flow is:

```text
blocks -> author/build -> validate -> run -> read outputs
```

For native-only graphs, this flow contains no provider setup. When a graph uses
Livepeer blocks, provider guidance explains only that endpoint uses configured
API access and Gateway SDK additionally requires a native authorization
maximum. The normal skill path describes the shared maximum and timeout in no
more than two sentences and does not teach ledger internals.

## 11. Acceptance Criteria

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

- `provider=gateway_sdk` without a caller-declared positive
  `max_price_wei` fails before graph or provider execution; absence never means
  unlimited spend.
- Two Gateway-backed blocks share one maximum and cannot cumulatively authorize
  more than the caller declared.
- The next authorization that would exceed the maximum fails before signer I/O.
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
- Making live A/V session coordination part of the generic workflow executor.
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
