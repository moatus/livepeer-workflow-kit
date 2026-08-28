# Delegated Gateway Work Queue for Remote Roboflow Execution

Status: architecture proposal for planning and review; not adopted, implemented,
or authorized for production use

Date: 2026-08-28

Related current decisions: Decision 021 (runtime convergence), Decision 023
(optional Gateway spend ceiling), Decision 026 (Gateway connection adapters),
Decision 028 (stock `InferencePipeline` host), and Decision 029 (persistent
capability sessions and media coordination)

Potential effect if adopted: requires a new decision and amendments to the
runtime-convergence and spend specifications. This proposal does not change the
current product merely by existing in the repository.

## 1. Executive Summary

This proposal describes how a Roboflow workflow can run as a remote Livepeer
capability while still invoking other Livepeer capabilities safely.

The central idea is a gateway-owned execution coordinator and durable child-job
queue:

1. A client asks a gateway to execute a product-level capability implemented by
   an approved Roboflow workflow.
2. The gateway creates one root execution containing the caller's deadline,
   funding, capability allowlist, and cancellation policy.
3. The gateway invokes a remote `roboflow/workflow-execution` runner through
   the ordinary Livepeer Gateway SDK path.
4. The remote runner initializes stock Roboflow `ExecutionEngine` or
   `InferencePipeline` and injects a `DelegatedLivepeerRuntime`.
5. When a Livepeer block executes, the delegated runtime does not receive
   signer credentials and does not construct the Gateway SDK. It submits a
   semantic child job back to the originating gateway.
6. The gateway admits that job against the root policy, reserves funding,
   places it on a durable queue, and uses its own Gateway SDK worker to execute
   the child capability on the Livepeer network.
7. The normalized result is delivered to the waiting block, and the stock
   Roboflow graph continues.
8. Root completion or cancellation closes the outer execution and every queued,
   running, or retained child resource exactly once.

The queue is asynchronous as infrastructure, but an ordinary Roboflow block
observes a bounded request/response operation. Parallel workflow branches may
submit independent child jobs concurrently. The gateway remains the sole owner
of credentials, provider routing, payment authorization, aggregate funding,
and durable execution state.

This design solves the credential and wallet problem in naive nested execution:
the caller's Gateway token never crosses into the remote Roboflow runner, and
the runner does not create an unrelated second wallet. It introduces new
complexity in durable orchestration, admission, idempotency, charge ambiguity,
funding and top-ups, cancellation, version negotiation, and runner capacity.

## 2. Terminology

| Term | Meaning in this proposal |
|---|---|
| Root execution | One caller-authorized composite operation owned by the gateway. |
| Outer capability | The Livepeer application whose implementation is a Roboflow workflow. |
| Remote Roboflow runner | A Livepeer runner that hosts stock Roboflow and approved workflow definitions. |
| Delegated runtime | The runtime injected into remote Livepeer blocks; it submits child jobs to the gateway instead of accessing a provider directly. |
| Child job | One semantic Livepeer capability invocation requested by a block in the remote workflow. |
| Execution lease | Short-lived, narrowly scoped authority allowing one runner identity to submit and observe child jobs under one root execution. |
| Coordinator | Gateway control-plane service owning root state, admission, funding, queueing, cancellation, and result delivery. |
| Worker | Gateway process that consumes an admitted child job and executes it through installed drivers and the Gateway SDK. |
| Funding authorization | The maximum native value the caller allows the gateway to authorize for the root execution. It is not the same as a final settled charge. |
| Reservation | Internal accounting that prevents concurrently admitted work from each consuming the same remaining authorization. |
| Top-up | An explicit increase in root funding authorization while the execution is still eligible to continue. |

The externally advertised Livepeer capability should describe a stable product
contract, such as `video/highlight-extraction`, rather than exposing Roboflow as
an implementation detail. A workflow version is the implementation of that
contract, not necessarily a separate public capability.

## 3. Goals

The design should:

- let an approved remote Roboflow workflow invoke installed Livepeer blocks;
- keep stock Roboflow responsible for graph semantics and execution;
- keep Gateway credentials, signer interaction, discovery, and payment inside
  the gateway trust boundary;
- give all outer and child work one root deadline, cancellation scope, and
  funding policy;
- support independent parallel workflow branches without overspending;
- make every network and payment attempt idempotent or safely non-retryable;
- expose stable progress and error records to both the caller and remote runner;
- permit manual or explicitly pre-authorized top-ups without silently creating
  unlimited spend;
- reject recursive or unbounded capability graphs before paid work where
  possible;
- preserve provider-neutral block contracts and normalized domain outputs;
- allow an initial finite implementation without requiring durable Roboflow
  workflow checkpoint/resume.

## 4. Non-Goals

The first version should not:

- accept arbitrary untrusted workflow JSON for remote execution;
- send a caller's composite Gateway token, signer headers, wallet material, or
  SDK objects to a runner;
- make a queue delivery claim equivalent to exactly-once remote execution;
- create a new provider enum value in the current Workflow Kit core without a
  governing amendment;
- make portable workflow JSON contain provider, budget, queue, callback,
  session, or credential fields;
- support unlimited recursion or arbitrary workflow-to-workflow calls;
- implement durable suspension and resumption of an arbitrary stock Roboflow
  graph in v1;
- convert USD and wei without an explicit authoritative conversion contract;
- assume an advertised `/discovery` route is executable, token-routable, or
  compatible with a driver;
- hide charge ambiguity by retrying after an uncertain paid attempt.

## 5. Current Architecture

The current product has two local stock Roboflow hosts:

```text
finite inputs + workflow
  -> stock Roboflow ExecutionEngine
  -> standard workflow outputs

video source + workflow
  -> stock Roboflow InferencePipeline
       -> persistent stock ExecutionEngine
       -> sequential frame executions
  -> prediction outputs
```

A mixed graph currently follows this path:

```text
local stock Roboflow host
  -> Livepeer block
  -> one local LivepeerRuntime
  -> capability driver
  -> endpoint or gateway_sdk application client
  -> remote capability runner
```

One process owns one `LivepeerRuntime` and one `RunLimits`. All Livepeer blocks
in that process share cancellation and the cumulative Gateway authorization
counter. Native-only workflows create no Livepeer runtime.

```mermaid
sequenceDiagram
    autonumber
    actor Caller
    participant Host as Local Workflow Kit
    participant RF as Stock Roboflow
    participant RT as LivepeerRuntime
    participant SDK as Gateway SDK
    participant Runner as Capability Runner

    Caller->>Host: workflow + inputs + runtime options
    Host->>RF: initialize stock host
    Host->>RT: create one runtime for mixed graph
    RF->>RF: execute stock blocks
    RF->>RT: Livepeer block calls execute_capability()
    RT->>SDK: discover, authorize, and call
    SDK->>Runner: proxied application request
    Runner-->>SDK: result
    SDK-->>RT: provider result
    RT-->>RF: normalized block result
    RF-->>Host: workflow outputs
    Host-->>Caller: safe result
```

### 5.1 Current limitation

If Roboflow itself is moved behind Livepeer as a remote capability, the current
process-local runtime cannot safely be reused:

```text
caller gateway
  -> paid outer Roboflow runner
       -> workflow reaches a Livepeer block
            -> needs discovery, signer, payment, and budget state
```

Naively giving the remote runner a Gateway token creates a second trust and
wallet boundary. It also makes the outer gateway unable to atomically enforce
one total ceiling across the outer Roboflow reservation and inner capability
calls. Passing the caller's token is unacceptable. Giving the runner an
operator token makes the workflow a separately funded composite service, which
can be valid but is a different pricing and liability model.

## 6. Proposed End State

The proposed system moves composite execution ownership to a gateway
coordinator while preserving stock Roboflow inside the outer runner:

```mermaid
flowchart TB
    Client[Client]

    subgraph Gateway[Gateway trust boundary]
        API[Execution API]
        Coordinator[Root Execution Coordinator]
        Ledger[Funding and Reservation Ledger]
        Queue[Durable Child-Job Queue]
        Results[Result and Event Store]
        Workers[Capability Workers]
        SDK[Livepeer Gateway SDK]
    end

    subgraph Network[Livepeer network]
        Orchestrator[Orchestrator discovery, proxy, payment]
        RFRunner[Remote Roboflow Runner]
        ChildRunner[Child Capability Runner]
    end

    subgraph RemoteRF[Inside Remote Roboflow Runner]
        Host[Stock ExecutionEngine or InferencePipeline]
        Blocks[Stock and Livepeer Blocks]
        Delegated[DelegatedLivepeerRuntime]
    end

    Client --> API
    API --> Coordinator
    Coordinator --- Ledger
    Coordinator --> Queue
    Queue --> Workers
    Workers --> SDK
    Coordinator --> SDK
    Coordinator --- Results
    SDK --> Orchestrator
    Orchestrator --> RFRunner
    RFRunner --- Host
    Host --> Blocks
    Blocks --> Delegated
    Delegated --> API
    Orchestrator --> ChildRunner
```

The remote Roboflow runner is still an ordinary Livepeer application. The
coordinator invokes it using public Gateway SDK discovery, authorization, and
call or reservation primitives. The child work returns to the gateway over a
separate, authenticated control-plane API.

The delegated runtime is not a third public provider in portable workflow JSON.
It is a host-supplied implementation of the existing runtime-shaped block
contract inside the approved remote runner.

## 7. Component Responsibilities

### 7.1 Client

The client supplies:

- the outer product capability and version or offering;
- bounded inputs or immutable object references;
- a root deadline;
- an initial native funding authorization;
- top-up policy, if any;
- optional maximum child-job count and allowed capability restrictions;
- an idempotency key for creating the root execution.

The client does not select child runner URLs and does not place provider
credentials in the workflow or input payload.

### 7.2 Gateway execution API

The API authenticates the caller and exposes root execution lifecycle:

```text
POST /v1/executions
GET  /v1/executions/{root_execution_id}
GET  /v1/executions/{root_execution_id}/events
POST /v1/executions/{root_execution_id}/topups
POST /v1/executions/{root_execution_id}/cancel
```

Runner-only child operations are separate:

```text
POST /v1/executions/{root_execution_id}/jobs
GET  /v1/executions/{root_execution_id}/jobs/{job_id}
GET  /v1/executions/{root_execution_id}/runner-events
POST /v1/executions/{root_execution_id}/runner-heartbeat
```

An event stream may use Server-Sent Events, WebSocket, or bounded long polling.
The semantic contract must not depend on one transport.

### 7.3 Root execution coordinator

The coordinator owns:

- root state and state transitions;
- workflow/capability contract selection;
- immutable workflow and input digests;
- caller authorization and tenant identity;
- the root deadline and cancellation state;
- allowed child capability and contract versions;
- maximum nesting depth and dependency-chain checks;
- initial funding and top-up admission;
- atomic funding reservations for parallel child jobs;
- outer runner invocation and lifecycle;
- child job admission, result delivery, and terminal cleanup;
- safe public errors and internal audit records.

It does not execute Roboflow steps and does not interpret capability-specific
payloads beyond schema, size, reference, and policy validation.

### 7.4 Funding and reservation ledger

The ledger is gateway-side durable state. It is not the current in-process
`RunLimits` object and cannot be added to its closed inventory without an
amendment.

At minimum, it records:

```text
initial_authorized_wei
topup_authorized_wei
total_authorized_limit_wei
reserved_wei
sdk_authorized_wei
released_reservation_wei
unpriced_attempt_count
settlement_state
```

All changes use a monotonic sequence and atomic compare-and-update operation.
Parallel jobs cannot each observe and consume the same remaining amount.

### 7.5 Remote Roboflow runner

The runner hosts:

- a pinned stock `inference` version;
- an allowlist of immutable workflow definitions;
- installed stock, third-party, and Livepeer block versions;
- stock `ExecutionEngine` for finite work;
- optionally stock `InferencePipeline` for a separately reviewed streaming
  application contract;
- the delegated runtime client;
- bounded working storage for approved media inputs and outputs;
- execution lease verification and heartbeat behavior.

The runner must not accept arbitrary Python imports, arbitrary plugin packages,
arbitrary local paths, or arbitrary workflow JSON from an untrusted caller.

### 7.6 Delegated Livepeer runtime

The delegated runtime presents the narrow interface required by installed
Livepeer blocks:

```python
class DelegatedLivepeerRuntime:
    async def execute_capability(
        self,
        capability_id: str,
        inputs: Mapping[str, Any],
    ) -> Mapping[str, Any]: ...

    def cancel(self) -> None: ...
    async def aclose(self) -> None: ...
```

For each call it:

1. validates the capability against the lease-visible allowlist;
2. derives a stable job idempotency key from root execution, workflow step,
   invocation ordinal, contract version, and canonical input digest;
3. uploads large payloads through an approved object path when required;
4. submits the child job to the coordinator;
5. waits for a terminal result under the child deadline;
6. validates the result envelope and returns normalized domain output;
7. maps stable coordinator errors to the block's existing failure boundary.

It never receives signer configuration, provider candidates, payment objects,
or unrestricted callback credentials.

### 7.7 Durable child-job queue

The queue provides:

- at-least-once delivery;
- per-tenant fairness;
- job priority bounded by root policy;
- visibility timeout and worker lease renewal;
- delayed retry only for explicitly retryable pre-payment failures;
- dead-letter quarantine for invalid or repeatedly failing infrastructure jobs;
- cancellation tombstones checked before each side effect;
- bounded retention and payload size.

The queue does not claim exactly-once provider execution. Exactly-once logical
behavior is built from idempotency, attempt records, and fail-closed handling of
ambiguous paid attempts.

### 7.8 Gateway capability workers

A worker:

1. claims one admitted job;
2. verifies root and job state are still active;
3. loads the pinned capability bundle and driver contract;
4. prepares domain inputs under the child deadline;
5. discovers compatible runners through the Gateway SDK;
6. obtains an enforceable quote or rejects the job;
7. atomically converts the job's reservation into an SDK authorization bound;
8. invokes the child capability;
9. validates and normalizes its result;
10. stores the immutable result and cost metadata;
11. publishes one terminal job event;
12. closes every provider resource exactly once.

Workers own provider application clients and drivers. Remote blocks submit
semantic capability requests rather than prepared provider requests so that
provider protocol code and credentials remain in the gateway.

### 7.9 Object and result storage

Large media must not be copied through queue messages. The gateway issues
short-lived, content-bound upload or download grants. A reference includes:

```text
object_id
tenant_id
content_type
content_length
sha256
expires_at
allowed_reader
```

Workers verify digest and size before provider work. Results are immutable and
content-addressed where practical. Public result envelopes contain opaque
object references, not internal bucket paths or credentials.

### 7.10 Event delivery

The coordinator stores an ordered root event log. The remote runner and caller
maintain independent cursors, so reconnecting does not require replaying the
workflow or provider operation.

Events include:

```text
root.created
root.funded
outer.discovering
outer.running
child.submitted
child.admitted
child.queued
child.running
child.awaiting_topup
child.succeeded
child.failed
root.cancelling
root.completed
root.failed
root.cancelled
```

The event log is an observation and coordination surface. It is not a second
Roboflow graph representation.

## 8. Media Storage and Data Flow

The work queue carries control messages and immutable object references, not
large media bodies. Durable input media, derived artifacts, and large provider
results live in a gateway-controlled object store. The remote Roboflow runner
and gateway workers use short-lived, narrowly scoped grants to read or write
those objects. Decoded frames and ordinary intermediate values remain transient
unless the workflow explicitly promotes them to durable artifacts.

This section describes the target model. The current repository does not
implement a central object store or delegated media queue.

### 8.1 Current repository behavior

The current local product has no single durable media store:

- finite workflows normally consume caller-local paths, URLs, or bounded input
  values;
- stock `InferencePipeline` reads the configured source and holds decoded
  frames transiently while scheduling workflow executions;
- the optional synchronized-media application uses bounded in-memory queues
  and an application-owned disk spool for backpressure;
- bounded audio materializes temporary WAV windows and normally deletes them
  after stock `ExecutionEngine` consumes them;
- capability drivers may create bounded temporary files while adapting a block
  input to an application protocol;
- remote capability applications may return inline data or provider URLs
  according to their reviewed contract;
- there is no current gateway-owned lifecycle tying all of those locations to
  one durable root execution.

Moving Roboflow execution to a remote runner changes the problem. Caller-local
paths are meaningless on another machine, media cannot be placed in queue
messages safely, and temporary provider URLs are not a sufficient durable
result contract. The gateway therefore becomes the authority for durable media
identity and access.

### 8.2 Target storage model

| Data | Target location | Durability |
|---|---|---|
| Original uploaded image, audio, or video | Gateway-controlled object store | Root or tenant retention policy |
| Derived media promoted by the workflow | Gateway-controlled object store | Root or tenant retention policy |
| Large child-capability output | Imported into gateway-controlled object store | Result retention policy |
| Root, job, object, grant, and funding metadata | Transactional gateway database | Audit and product policy |
| Child queue message | Durable queue | Until terminal delivery and queue retention expiry |
| Queue payload media | Prohibited | Not applicable |
| Remote Roboflow scratch files | Runner-local bounded scratch directory | Ephemeral |
| Decoded video frames | Runner memory or bounded decoder buffers | Transient |
| Gateway worker temporary files | Worker-local bounded scratch directory | Ephemeral |
| Persistent-stream frame buffers | Bounded memory plus optional encrypted spool | Transient unless explicitly retained |
| Small normalized JSON results | Durable result record, optionally inline | Result retention policy |
| Provider-owned temporary storage | Outside gateway control | Provider contract only |

The object-store vendor is deliberately undecided. S3, GCS, MinIO, or another
blob store may satisfy the contract. Product semantics depend on immutable
object identity, scoped access, integrity validation, retention, and deletion,
not on a vendor-specific URL.

### 8.3 Object record

Every durable object has gateway metadata separate from its storage address:

```json
{
  "object_id": "obj_123",
  "tenant_id": "tenant_456",
  "root_execution_id": "exec_123",
  "role": "root_input",
  "content_type": "video/mp4",
  "content_length": 48210392,
  "sha256": "...",
  "state": "available",
  "created_at": "2026-08-28T18:00:00Z",
  "retention_class": "execution_result",
  "expires_at": "2026-09-04T18:00:00Z"
}
```

An `object_id` is opaque and tenant-bound. It is not a bucket key, filesystem
path, permanent public URL, or credential. The recorded digest and length are
immutable after the object becomes `available`.

Recommended object states are:

```text
ALLOCATED
  -> UPLOADING
  -> VERIFYING
  -> AVAILABLE
  -> RETENTION_PENDING
  -> DELETING
  -> DELETED

Terminal alternatives:
  REJECTED
  QUARANTINED
  DELETE_FAILED
```

No root or child job may consume an object before `AVAILABLE`.

### 8.4 End-to-end media path

```mermaid
flowchart LR
    Client[Client]
    Upload[Gateway Upload API]
    Store[(Gateway Object Store)]
    Metadata[(Object Metadata)]
    Coordinator[Execution Coordinator]
    Outer[Remote Roboflow Runner]
    Scratch[Ephemeral Runner Scratch]
    Block[Livepeer Block]
    Queue[Child Job Queue]
    Worker[Gateway Capability Worker]
    Child[Child Capability Runner]
    Results[Root Result]

    Client -->|bounded upload| Upload
    Upload -->|media bytes| Store
    Upload -->|digest, size, type| Metadata
    Client -->|object_id| Coordinator
    Coordinator -->|scoped read grant| Outer
    Store -->|stream or download| Outer
    Outer -->|optional materialization| Scratch
    Scratch -->|local path or decoded input| Block
    Block -->|object_ref, never raw large media| Queue
    Queue --> Worker
    Store -->|verified bytes or scoped URL| Worker
    Worker -->|reviewed application protocol| Child
    Child -->|inline or large output| Worker
    Worker -->|import large output| Store
    Worker -->|normalized result and object_ref| Outer
    Outer --> Results
    Results -->|object_ref| Client
    Store -->|short-lived download grant| Client
```

The same object may be read by the outer runner and a child worker without
being copied into a second durable object when the capability contract accepts
the original encoding. A new object is created when a transformation changes
bytes, encoding, ownership, or retention semantics.

### 8.5 Initial client upload

The preferred finite-input sequence is upload first, then create the root:

```mermaid
sequenceDiagram
    autonumber
    actor Client
    participant GW as Gateway Upload API
    participant Store as Object Store
    participant DB as Object Metadata

    Client->>GW: Request upload allocation with type and maximum size
    GW->>DB: Create tenant-bound ALLOCATED object
    GW-->>Client: Short-lived write grant and object_id
    Client->>Store: Upload bounded media
    Store-->>GW: Upload completion notification
    GW->>Store: Read metadata or bounded verification stream
    GW->>GW: Verify size, content type, and SHA-256
    GW->>DB: Mark object AVAILABLE
    GW-->>Client: Verified object reference
    Client->>GW: Create root execution using object_id and digest
```

The gateway must not begin paid outer discovery or execution until every
required input object is available and matches the root request. An abandoned
or incomplete upload expires without creating a paid execution.

For small JSON, text, or tightly bounded image inputs, the API may accept inline
content and import it into the same object model. The resulting root contract
still uses an immutable digest.

### 8.6 Access by the remote Roboflow runner

The coordinator grants the selected outer runner access only after validating
the workflow contract, input objects, execution lease, and initial funding.
Two transfer forms are reasonable:

1. **Short-lived object-store grant.** The runner receives a read-only signed
   URL scoped to one object and short expiration. This is operationally simple
   but the outer orchestrator may observe application request contents, so a
   replayable bearer URL should have minimal lifetime and audience.
2. **Gateway-mediated read.** The runner reads
   `/v1/executions/{root}/objects/{object_id}` using its runner-bound execution
   proof. This gives the gateway stronger access control and revocation but
   places gateway bandwidth in the entire media data path.

Production planning should prefer proof-bound or audience-bound grants where
the storage platform supports them. A permanent public URL is not acceptable.

The remote runner chooses one of two stock-compatible forms:

```text
object read stream
  -> bounded runner scratch file
  -> local path supplied to a finite WorkflowParameter

or

short-lived HTTP source
  -> stock InferencePipeline source decoder
  -> transient frames supplied to WorkflowImage
```

Runner scratch policy must define an execution-specific directory, byte quota,
filesystem permissions, cleanup deadline, and prohibition on arbitrary paths.
The runner may expose an approved scratch path to a block only after resolving
it beneath that execution directory.

### 8.7 Derived media produced inside Roboflow

A stock or third-party block may create an image, audio file, clip, or other
media artifact in runner scratch. Before a delegated Livepeer block can use it
as a child input, the delegated runtime promotes it into gateway storage:

```mermaid
sequenceDiagram
    participant RF as Remote Roboflow Runner
    participant DR as Delegated Runtime
    participant GW as Gateway Object API
    participant Store as Object Store
    participant Queue as Child Job Queue

    RF->>RF: Stock block creates approved scratch artifact
    RF->>DR: Livepeer block passes bounded local artifact
    DR->>DR: Resolve beneath execution scratch and inspect type/size
    DR->>GW: Request child-input upload allocation
    GW-->>DR: Short-lived write grant and object_id
    DR->>Store: Upload artifact while hashing
    Store-->>GW: Upload completion
    GW->>GW: Verify digest, size, tenant, root, and role
    GW-->>DR: AVAILABLE object reference
    DR->>Queue: Submit semantic child job with object_ref
    DR->>RF: Delete local artifact when no longer needed
```

The delegated runtime must reject paths outside approved scratch, symbolic-link
escapes, device files, unknown media types, and files exceeding declared
bounds. It must not turn arbitrary runner filesystem paths into downloadable
objects.

Promotion is optional when the block input already refers to an immutable
gateway object in an encoding accepted by the child contract.

### 8.8 Transfer from gateway worker to child runner

The gateway worker resolves a child `object_ref`, verifies tenant/root access,
checks digest and size, and then uses the transfer shape owned by the reviewed
capability driver and connection adapter:

| Child application input contract | Worker behavior |
|---|---|
| JSON media URL | Issue a short-lived child-scoped read grant and place it in the driver-owned request field. |
| JSON base64 | Read a strictly bounded object, encode it, and enforce total request size before provider work. |
| Raw HTTP body | Stream verified bytes through an SDK-supported paid request contract. |
| Multipart | Materialize or stream bounded parts only when the public SDK supports enforceable paid multipart. |
| Persistent frames | Use the reviewed streaming driver and bounded transport, not one object per frame. |

The queue and coordinator remain media-agnostic. They validate the envelope and
policy, while the driver owns application field names, encoding, paths, and
response semantics.

If the installed SDK cannot carry the reviewed media shape while preserving
payment and spend controls, execution fails before media disclosure, signer
I/O, or provider work. The worker must not bypass the SDK with private direct
HTTP merely because it can resolve the object.

### 8.9 Child output ingestion

Small normalized results may remain inline. Large or externally hosted results
should be imported before the child becomes `SUCCEEDED`:

```text
child result bytes or temporary provider URL
  -> gateway worker validates declared result contract
  -> bounded fetch or stream
  -> malware/content policy where applicable
  -> digest and size verification
  -> gateway object store
  -> immutable object_ref in normalized child result
```

The provider URL is an input to ingestion, not the durable user-facing result.
It may expire, contain provider topology, or be readable outside the caller's
tenant. Public results therefore prefer gateway object references.

If provider work succeeded but durable output ingestion fails, the worker must
retry only the storage/fetch finalization that is known safe. It must not repeat
the provider operation. If the provider URL expires before recovery and the
result cannot be reconstructed without another paid call, the job terminates
with a result-persistence failure and retains its cost/charge metadata.

### 8.10 Result delivery to the runner and client

The remote block receives normalized domain data plus object references:

```json
{
  "status": "completed",
  "data": {
    "transcript": "...",
    "audio": {
      "object_ref": "obj_output_789",
      "sha256": "...",
      "content_type": "audio/wav",
      "content_length": 123456
    }
  },
  "provider_metadata": {
    "provider": "gateway_sdk"
  }
}
```

If a downstream Roboflow block requires a local path, the delegated runtime may
materialize that object into the same bounded execution scratch area. This is a
host adaptation and does not change the durable object identity returned in the
outer result.

The final client response contains inline JSON and opaque object references.
An authorized client requests a fresh short-lived download grant when it wants
the bytes. Results should not persist signed URLs because those URLs expire and
act as bearer credentials.

### 8.11 Retention and deletion

Retention is a product and tenant policy, not a workflow field. Planning should
define at least:

| Object class | Suggested initial behavior |
|---|---|
| Incomplete uploads | Delete after a short upload timeout. |
| Runner and worker scratch | Delete immediately after consumption or terminal cleanup. |
| Root input objects | Retain for the root lifetime plus the tenant's input-retention period. |
| Successful durable outputs | Retain according to result policy or explicit artifact retention. |
| Failed-execution derived objects | Short diagnostic retention, then delete unless legally required. |
| Quarantined objects | Isolate from execution and retain only for security review policy. |
| Event and accounting metadata | Retain independently from media according to audit policy. |
| Signed access grants | Expire in minutes and never outlive the object or root authorization. |

Reference tracking prevents deletion while an active admitted or running job
owns the object. Root completion releases execution references; tenant-level
retention may keep selected inputs or results. Deletion is asynchronous,
idempotent, and auditable.

Deleting object bytes does not necessarily delete accounting records. Durable
metadata should retain only the minimum non-sensitive digest, size, type,
timestamps, and deletion proof required by audit policy.

### 8.12 Cancellation and media cleanup

Root cancellation:

1. revokes or expires future runner and worker grants where supported;
2. stops active gateway-mediated transfers;
3. prevents new media promotions and child submissions;
4. leaves already authorized provider attempts to the normal charge-ambiguity
   and cleanup policy;
5. deletes runner and worker scratch;
6. releases active object references held by queued jobs;
7. schedules unretained derived objects and incomplete outputs for deletion;
8. preserves explicitly retained root inputs and completed outputs according to
   tenant policy.

An object-store deletion failure does not restart provider work. It produces a
cleanup alert and retryable deletion task while the root's application result
and cost outcome remain unchanged.

### 8.13 Streaming exception

Persistent audio or video should not create one durable object per frame:

```text
live source
  -> bounded in-memory handoff
  -> optional encrypted disk spool under pressure
  -> gateway worker or retained child session
  -> normalized incremental events
```

Only explicitly retained windows, clips, checkpoints, or final artifacts are
promoted to the object store. The stream contract must define flow control,
spool limits, discontinuities, cancellation, and ongoing funding. A spool is
recoverable execution state, not a durable media archive.

The first delegated-work implementation should remain finite. Persistent media
extends both the job protocol and funding lifecycle and belongs to a later
reviewed phase.

### 8.14 Media-specific failures

| Failure | Required behavior |
|---|---|
| Upload never completes | Expire allocation and reject root creation without paid work. |
| Size or digest mismatch | Quarantine or delete object and fail validation. |
| Unsupported content type | Reject before outer execution. |
| Runner grant expires before read | Renew only while the same root and runner lease remain active. |
| Runner scratch quota exceeded | Fail the workflow safely and clean partial files. |
| Derived path escapes scratch | Treat as a security violation and cancel the root. |
| Object deleted while referenced | Ledger/reference invariant violation and root failure. |
| Child cannot consume declared media shape | Fail compatibility before provider work. |
| Provider result URL cannot be fetched | Fail result persistence without repeating provider work. |
| Object store unavailable before child admission | Keep job unadmitted or fail safely with no child charge. |
| Object store fails after provider success | Retry storage finalization only and preserve charge metadata. |
| Client download grant expires | Issue a new grant if object and caller authorization remain valid. |
| Cancellation races with upload | Complete verification into an unreferenced object or abort, then apply deletion policy. |
| Streaming spool fills | Emit an explicit gap/failure according to the streaming contract; never drop silently. |

### 8.15 Open media decisions

Planning must still decide:

- object-store vendor and regional placement;
- maximum inline, uploaded, derived, and downloaded object sizes;
- whether initial uploads go directly to storage or through the gateway;
- proof-bound signed URL support and acceptable exposure through the
  orchestrator proxy;
- encryption keys and tenant isolation model;
- malware scanning and media-content validation requirements;
- supported remote URL import policy, if any;
- result retention defaults and user-controlled deletion;
- data residency, privacy, and compliance obligations;
- egress accounting and whether it is part of the root price;
- recovery behavior when provider output is successful but cannot be imported;
- whether the outer runner may stream an object directly into
  `InferencePipeline` or must materialize it first;
- the first persistent-media flow, if one is eventually admitted.

## 9. End-to-End Sequence

```mermaid
sequenceDiagram
    autonumber
    actor Client
    participant GW as Gateway Coordinator
    participant Ledger as Funding Ledger
    participant SDK as Gateway SDK
    participant Orch as Livepeer Orchestrator
    participant RF as Remote Roboflow Runner
    participant Queue as Child-Job Queue
    participant Worker as Gateway Worker
    participant Child as Child Capability Runner

    Client->>GW: Create root execution<br/>capability, inputs, deadline, initial funding
    GW->>GW: Authenticate and validate contract
    GW->>Ledger: Establish root funding authorization
    Ledger-->>GW: Funding state and sequence
    GW->>GW: Issue short-lived runner execution lease

    GW->>SDK: Discover outer Roboflow capability
    SDK->>Orch: Select and authorize outer runner
    Orch-->>SDK: Selected route
    SDK->>Orch: Invoke approved workflow + lease
    Orch->>RF: Proxy application request

    RF->>RF: Validate lease and workflow digest
    RF->>RF: Initialize stock Roboflow host
    RF->>RF: Inject DelegatedLivepeerRuntime
    RF->>RF: Execute native steps

    RF->>GW: Submit semantic child job
    GW->>GW: Validate lease, depth, capability, deadline
    GW->>Ledger: Reserve maximum child authorization

    alt Funding available
        Ledger-->>GW: Reservation committed
        GW->>Queue: Enqueue admitted job
        GW-->>RF: Accepted with child_job_id
    else Funding insufficient but top-up allowed
        Ledger-->>GW: Insufficient available authorization
        GW-->>RF: Job awaiting_topup
        GW-->>Client: funding.topup_required
        Client->>GW: Explicit top-up authorization
        GW->>Ledger: Increase root authorization
        Ledger-->>GW: Top-up committed
        GW->>Queue: Enqueue admitted job
        GW-->>RF: Job admitted
    else Funding unavailable or policy forbids top-up
        Ledger-->>GW: Rejected
        GW-->>RF: BUDGET_REJECTED
        RF->>RF: Fail block and graph safely
    end

    Queue->>Worker: Deliver job under worker lease
    Worker->>GW: Confirm root active
    Worker->>SDK: Discover exact child capability/profile
    SDK->>Orch: Discover candidates
    Orch-->>SDK: Candidate and price metadata
    Worker->>Ledger: Bind reservation to authorization attempt
    Ledger-->>Worker: Approved bound
    Worker->>SDK: Execute with payment authorizer
    SDK->>Orch: Paid child call or reservation
    Orch->>Child: Proxy application protocol
    Child-->>Orch: Capability result
    Orch-->>SDK: Provider result
    SDK-->>Worker: Result and safe cost metadata
    Worker->>Worker: Normalize and validate
    Worker->>GW: Store terminal result and reconcile reservation
    GW-->>RF: child.succeeded + result reference

    RF->>RF: Return block output and continue graph
    RF-->>Orch: Final workflow outputs
    Orch-->>SDK: Outer result
    SDK-->>GW: Outer result
    GW->>Ledger: Final reconciliation
    GW->>GW: Cancel leftovers and close root
    GW-->>Client: Final outputs and cost summary
```

## 10. Parallel Branches

Parallel Roboflow branches may produce independent child jobs. Admission is
serialized only around the funding ledger, not around execution:

```mermaid
sequenceDiagram
    participant RF as Remote Roboflow
    participant GW as Coordinator
    participant Ledger as Funding Ledger
    participant A as Audio Worker
    participant V as Vision Worker

    par Audio branch
        RF->>GW: Submit transcription job
        GW->>Ledger: Reserve audio maximum
        Ledger-->>GW: Reserved
        GW->>A: Queue audio job
    and Vision branch
        RF->>GW: Submit image-analysis job
        GW->>Ledger: Reserve vision maximum
        Ledger-->>GW: Reserved
        GW->>V: Queue vision job
    end

    A-->>GW: Transcript result and reconciliation
    V-->>GW: Vision result and reconciliation
    GW-->>RF: Both terminal job events
    RF->>RF: Continue dependent steps
```

If only one job can be funded, deterministic policy decides which reservation
wins. Recommended ordering is submission sequence within one root, combined
with tenant-level fairness across roots. Do not let worker race timing decide
which branch receives authorization.

## 11. Root and Job State Machines

### 11.1 Root execution states

```text
CREATED
  -> VALIDATING
  -> AWAITING_INITIAL_FUNDING
  -> READY
  -> OUTER_DISCOVERING
  -> OUTER_RUNNING
  -> COMPLETING
  -> COMPLETED

Terminal alternatives from applicable states:
  FAILED
  CANCELLING -> CANCELLED
  DEADLINE_EXCEEDED
  FUNDING_EXPIRED
```

`COMPLETED` means the outer result is durable and all owned child resources
have reached terminal cleanup. A successful Roboflow response alone is not
enough if child cleanup or settlement is still unresolved.

### 11.2 Child job states

```text
SUBMITTED
  -> VALIDATING
  -> AWAITING_TOPUP
  -> ADMITTED
  -> QUEUED
  -> DISCOVERING
  -> AUTHORIZING
  -> RUNNING
  -> NORMALIZING
  -> SUCCEEDED

Terminal alternatives:
  REJECTED
  FAILED
  CANCELLED
  DEADLINE_EXCEEDED
  BUDGET_REJECTED
  CHARGE_AMBIGUOUS
```

Every transition is conditional on the expected prior state and increments a
monotonic record version. Terminal states are immutable except for additive
settlement annotations.

## 12. Contracts

### 12.1 Root creation request

Illustrative shape:

```json
{
  "idempotency_key": "client-order-42",
  "capability": "video/highlight-extraction",
  "contract_version": "1",
  "workflow_offering": "highlight-extraction-2026-08",
  "inputs": {
    "video": {
      "object_ref": "objects/video-123",
      "sha256": "..."
    }
  },
  "deadline": "2026-08-28T19:00:00Z",
  "funding": {
    "initial_authorization_wei": "1000000000000000",
    "topup_mode": "manual",
    "maximum_total_authorization_wei": "3000000000000000"
  },
  "policy": {
    "allowed_child_capabilities": [
      "audio.transcription",
      "text.completion"
    ],
    "maximum_child_jobs": 8,
    "maximum_nesting_depth": 1
  }
}
```

Integers representing wei are encoded as canonical decimal strings at API
boundaries. Boolean, float, negative, zero where positive is required,
fractional, over-precision, and overflow values are rejected.

### 12.2 Execution lease

Illustrative public projection:

```json
{
  "root_execution_id": "exec_123",
  "lease_id": "lease_123",
  "audience": "gateway-child-job-api",
  "runner_identity": "sha256:...",
  "workflow_digest": "sha256:...",
  "allowed_capabilities_digest": "sha256:...",
  "maximum_nesting_depth": 1,
  "expires_at": "2026-08-28T19:00:00Z",
  "proof_method": "runner-bound"
}
```

The runner receives an opaque or proof-of-possession credential, not a bearer
credential with general gateway authority. Because an orchestrator proxies the
outer request, the design must assume proxy-visible bearer material can be
observed. Production authorization should therefore be bound to the selected
runner identity or an ephemeral runner key and should be useless when replayed
by another party.

### 12.3 Child job request

```json
{
  "job_id": "job_456",
  "idempotency_key": "exec_123:step_transcribe:0:sha256:...",
  "parent_step_id": "step_transcribe",
  "capability": "audio.transcription",
  "contract_version": "audio.transcription@v1",
  "inputs": {
    "audio": {
      "object_ref": "objects/audio-789",
      "sha256": "...",
      "content_type": "audio/wav"
    }
  },
  "deadline": "2026-08-28T18:58:00Z",
  "dependency_chain": [
    "video/highlight-extraction"
  ]
}
```

The job does not contain provider credentials, signer URLs, runner URLs, SDK
objects, or arbitrary callback URLs. The gateway decides provider routing from
trusted installed bindings and root policy.

### 12.4 Child result

```json
{
  "job_id": "job_456",
  "state": "SUCCEEDED",
  "contract_version": "audio.transcription@v1",
  "result": {
    "status": "completed",
    "data": {
      "text": "...",
      "segments": []
    },
    "provider_metadata": {
      "provider": "gateway_sdk",
      "cost": {
        "native": {
          "authorized_wei": "...",
          "paid_wei": "unknown"
        }
      }
    }
  },
  "result_sha256": "...",
  "attempt_count": 1
}
```

Provider metadata cannot overwrite normalized domain data. Public errors never
include raw SDK exceptions, credentials, runner URLs, payment material, or
unredacted application payloads.

## 13. Capability and Workflow Versioning

Remote composition needs a compatibility handshake across four versions:

```text
outer capability contract
approved workflow digest
Livepeer block version
gateway driver/result contract version
```

The coordinator must reject execution before the outer paid call when the
approved workflow manifest declares a child contract the gateway cannot
execute. The runner must reject a lease whose workflow digest or block bundle
does not match its installed deployment.

An approved workflow manifest should declare:

- public capability and contract version;
- immutable workflow digest;
- required block discriminators and versions;
- possible child capability contracts;
- upper bound on child invocation count where statically knowable;
- finite or streaming host requirement;
- expected resource class;
- pricing model and maximum metered duration;
- whether child calls may run concurrently.

This manifest is deployment metadata, not portable workflow JSON.

## 14. Pricing and Funding Model

### 14.1 Pricing layers

A composite execution may incur several economically distinct costs:

```text
outer Roboflow runner:
  startup or fixed charge
  + active compute duration
  + time spent waiting for child jobs, if metered

child capabilities:
  fixed per operation
  or metered seconds
  or another reviewed native work unit

gateway service:
  optional coordination fee
  + durable storage and egress policy
```

The public quote must state whether the price is:

- all-inclusive;
- outer execution plus itemized child authorizations;
- operator-funded children hidden behind a fixed outer price;
- estimated with a caller-authorized hard maximum.

The recommended model for this design is a caller-authorized root maximum with
itemized outer and child native authorizations. The gateway owns enforcement
and exposes a safe aggregate summary.

### 14.2 Initial funding

Before invoking the outer runner, the gateway should require enough initial
authorization for:

1. the outer runner's minimum reservation or fixed charge;
2. a declared startup interval for metered outer execution;
3. the minimum viable first child job set, if predictable;
4. a small explicit padding policy required by the SDK contract;
5. no hidden contingency amount.

The initial amount is caller authority, not a prediction silently derived from
route pricing. Discovery may calculate and display a required minimum, but the
caller must approve the actual maximum.

If initial funding is below the minimum, the root remains
`AWAITING_INITIAL_FUNDING` and no outer discovery, reservation, signer, or paid
operation occurs.

### 14.3 Reservation accounting

For a priced job:

```text
worst_case_units =
  1                                      for fixed work
  ceil(operation_timeout_seconds)        for wei/seconds
  reviewed upper bound                   for another supported unit

job_reservation_wei =
  padded_unit_price_wei * worst_case_units
```

Admission succeeds only when:

```text
total_authorized_limit_wei
  - sdk_authorized_wei
  - reserved_wei
  >= job_reservation_wei
```

The reservation is not reported as paid. It prevents parallel oversubscription.
When the SDK authorizes value, the ledger moves the corresponding amount from
reserved to authorized atomically. Unused reservation is released after a
terminal result or confirmed pre-authorization failure.

### 14.4 Top-up modes

V1 should support two explicit modes:

| Mode | Behavior |
|---|---|
| `disabled` | Insufficient funding fails the child and root according to workflow error policy. |
| `manual` | The job enters `AWAITING_TOPUP`; the client receives an event and must approve an increment before a bounded deadline. |

A later `preauthorized` mode may allow automatic increments only when the
caller supplied all of:

- maximum total authorization;
- maximum amount per increment;
- maximum number of increments;
- allowed capability contracts;
- top-up expiration;
- a valid funding source or account allowance.

There is no unlimited or implicit automatic top-up. A top-up changes the root
authorization limit; it never rewrites a job price or retroactively approves an
attempt that was already rejected.

### 14.5 Manual top-up sequence

```mermaid
sequenceDiagram
    actor Client
    participant Runner as Remote Roboflow Runner
    participant GW as Gateway Coordinator
    participant Ledger as Funding Ledger
    participant Queue as Child Queue

    Runner->>GW: Submit child job
    GW->>Ledger: Request reservation
    Ledger-->>GW: Insufficient available authorization
    GW->>GW: Mark job AWAITING_TOPUP
    GW-->>Runner: Pending - do not resubmit
    GW-->>Client: topup_required with safe quote

    alt Client approves before deadline
        Client->>GW: Top up root by exact amount
        GW->>Ledger: Validate and commit increment
        Ledger-->>GW: New authorization sequence
        GW->>Queue: Admit original job exactly once
        GW-->>Runner: child.admitted
    else Client rejects or deadline expires
        GW->>GW: Mark child BUDGET_REJECTED
        GW-->>Runner: Stable budget failure
        Runner->>Runner: Fail or branch according to workflow semantics
    end
```

The remote block waits under a bounded top-up deadline. Repeated submissions
with the same idempotency key return the existing job and do not create new
funding requests.

### 14.6 Funding source choices

Planning must choose one concrete initial funding model:

1. **Account allowance:** the gateway enforces a per-root sub-limit against an
   existing caller account allowance. Simplest operationally, but requires
   trustworthy account accounting.
2. **Pre-funded balance:** the caller deposits value into a gateway balance
   before root creation. Clear availability, but introduces custody,
   reconciliation, withdrawal, and regulatory concerns.
3. **Per-root payment authorization:** the caller or signer creates scoped
   authority for one root. Best isolation if supported by public SDK/signer
   primitives.
4. **Operator-funded composite:** the gateway or outer runner pays children and
   charges one outer price. Simple caller experience, but the operator assumes
   downstream price and failure risk.

This proposal recommends account allowance for an initial controlled service
or a public per-root authorization primitive when available. It does not
recommend sending a payer credential to the remote runner.

### 14.7 Settlement and refunds

The system must distinguish:

```text
reserved       internal hold, not sent to signer
authorized     approved for an SDK/payment attempt
paid           confirmed provider/network charge when observable
settled        final external settlement when observable
released       unused internal reservation
unknown        charge outcome cannot be proven
```

Completing a root releases unused internal reservations immediately. Returning
or withdrawing actual external funds depends on the selected funding source
and cannot be implied by releasing an internal reservation.

If a paid attempt's outcome is ambiguous, its authorization remains consumed
for root-limit purposes until authoritative charge clearance proves otherwise.
The gateway must not top up and retry merely to conceal uncertainty.

### 14.8 Outer runner waiting cost

In v1, a Roboflow block waits while its child job runs. A metered outer session
may therefore charge for time spent waiting. The quote must expose that fact.
Mitigations include:

- short, enforced child deadlines;
- selecting fixed-price outer runners where appropriate;
- separate capacity pools for outer Roboflow and child capabilities;
- a gateway coordination discount or pricing policy for wait time;
- later checkpoint/resume only after stock Roboflow exposes a supported durable
  continuation contract.

The product must not claim that workflow suspension eliminates outer metering
when the outer runner remains reserved.

## 15. Idempotency and Delivery Semantics

Distributed exactly-once execution is not assumed. The design uses at-least-once
delivery and exactly-once logical admission.

### 15.1 Root idempotency

One tenant and root idempotency key map permanently, for the retention window,
to one root execution and immutable request digest. Reuse with a different
digest fails.

### 15.2 Child idempotency

One root and child idempotency key map to one immutable job. Duplicate
submissions return the existing job state and result reference.

### 15.3 Attempt ledger

Every provider attempt records:

```text
attempt_id
job_id
candidate_identity_digest
request_digest
state_before_network
payment_authorization_state
provider_call_state
charge_clearance_state
started_at
ended_at
```

Raw runner or orchestrator URLs remain protected internal data. Safe public
records use approved identity digests and namespaced metadata.

### 15.4 Retry policy

Automatic retry is allowed only when the gateway proves all of:

- the failure occurred before payment authorization;
- no application request may have been accepted;
- the job deadline remains active;
- the attempt budget and retry policy permit it;
- the candidate-selection contract remains valid.

After authorization or ambiguous delivery, the default terminal state is
`CHARGE_AMBIGUOUS`, not retry. Any future charged-candidate failover requires a
separate reviewed policy and authoritative account charge clearance.

## 16. Cancellation and Cleanup

Cancellation propagates from root to every component:

```mermaid
sequenceDiagram
    actor Client
    participant GW as Coordinator
    participant Queue as Child Queue
    participant Worker as Gateway Worker
    participant RF as Remote Roboflow Runner
    participant SDK as Gateway SDK

    Client->>GW: Cancel root execution
    GW->>GW: Atomically mark CANCELLING
    GW->>Queue: Tombstone queued jobs
    GW->>Worker: Cancel in-flight child work
    GW-->>RF: root.cancelled event
    RF->>RF: Cancel delegated runtime and stock host
    Worker->>SDK: Cancel and close owned SDK resources
    GW->>SDK: Terminate/release outer session
    GW->>GW: Reconcile attempts and reservations
    GW-->>Client: CANCELLED or CHARGE_AMBIGUOUS summary
```

Cleanup ordering is:

1. reject new child submissions;
2. publish cancellation to runner and workers;
3. cancel queued work;
4. cancel and close child provider resources;
5. terminate and join the stock Roboflow host;
6. release the outer Livepeer session;
7. reconcile funding and mark the root terminal.

Every closer is idempotent. Cleanup failures are recorded without replacing a
more important application or charge-ambiguity error.

## 17. Failure and Error Scenarios

Public errors should use stable codes, safe summaries, retryability, and charge
possibility. The table below is a planning baseline.

| Scenario | Detection point | Expected outcome | May have been charged? | Automatic retry? |
|---|---|---|---|---|
| Invalid workflow offering or digest | Root validation | Reject root before provider work | No | No |
| Incompatible block/driver contract | Root validation or runner handshake | Fail before outer execution where possible | Usually no; outer may be charged if runner reports late | No |
| Initial funding too low | Root funding admission | `AWAITING_INITIAL_FUNDING` | No | Only after explicit funding |
| Outer capability has no runner | Outer discovery | Fail root safely | No | Bounded rediscovery only if policy allows |
| Outer price is missing or unsupported | Outer discovery | Fail closed | No | No |
| Outer call accepted but response lost | Outer invocation | `CHARGE_AMBIGUOUS` unless SDK proves otherwise | Yes/unknown | No |
| Runner lease invalid or expired | Runner startup or child submission | Reject request; fail outer graph | Outer possibly; child no | No |
| Runner identity does not match lease | Child submission | Security failure and root cancellation | Outer possibly; child no | No |
| Duplicate child submission | Coordinator idempotency check | Return original job | No new charge | No new execution |
| Same key with different payload | Coordinator idempotency check | Reject as conflict | No new charge | No |
| Disallowed child capability | Child validation | Reject child before queueing | Outer may continue charging | No |
| Dependency cycle or excess nesting | Child validation | Reject child and normally fail root | Outer may continue charging until stopped | No |
| Child job count exceeded | Child validation | Reject and cancel/fail according to policy | No new child charge | No |
| Insufficient root funding | Ledger admission | `AWAITING_TOPUP` or `BUDGET_REJECTED` | No child charge | Only after top-up |
| Top-up authorization fails | Funding API | Leave original job pending until deadline or fail | No new child charge | Caller action only |
| Concurrent top-ups race | Ledger compare-and-update | Commit at most intended increments; return current sequence | No duplicate authorization | Safe request replay only |
| Queue unavailable | Child admission | Do not acknowledge admission until durable write; release reservation if aborted | No child charge | Safe infrastructure retry |
| Queue message delivered twice | Worker claim | One logical attempt record wins | No duplicate if correctly fenced | Duplicate delivery is ignored |
| Worker crashes before authorization | Worker lease timeout | Requeue with same job and new attempt lease | No | Yes |
| Worker crashes after authorization | Attempt reconciliation | `CHARGE_AMBIGUOUS` until authoritative clearance | Yes/unknown | No |
| Child discovery finds no runner | Worker discovery | Stable child failure; release unused reservation | No | Optional bounded rediscovery |
| Child price exceeds reservation | Pre-authorization binding | Top-up request or budget failure before signer I/O | No | After explicit top-up |
| Child price is absent/unpriced | Pre-authorization binding | Fail closed unless root explicitly allowed unpriced work | Possibly only if explicitly allowed | No implicit retry |
| SDK lacks requested spend controls | Static capability admission | Fail before source, signer, or provider work | No | No |
| Child runner returns malformed output | Driver normalization | Fail child; retain attempt/cost metadata | Possibly | No |
| Result store unavailable after successful child | Worker finalization | Keep attempt non-terminal and retry durable result write, not provider call | Yes | Storage retry only |
| Event stream disconnects | Runner/client cursor | Reconnect and replay durable events | No new charge | Yes, event delivery only |
| Remote Roboflow runner crashes | Outer session/status | Cancel children; reconcile outer attempt | Outer possibly; completed children possibly | No outer retry without clearance |
| Runner stops heartbeating while waiting | Coordinator lease monitor | Cancel root and children after grace interval | Possibly | No |
| Gateway coordinator restarts | Durable recovery scan | Rebuild timers and reconcile active roots | Depends on attempts | State-dependent |
| Root deadline expires | Coordinator timer | Cancel outer and child work | Possibly | No |
| Client cancellation races with success | Versioned terminal compare-and-update | First valid terminal transition wins; cleanup still runs | Possibly | No |
| Child cancellation not acknowledged | Worker cleanup deadline | Mark cleanup failure/charge ambiguity and continue root cleanup | Possibly | No |
| Outer runner and child runner compete for same scarce capacity | Admission/scheduling telemetry | Avoid circular capacity pool or reject before deadlock | Outer may accrue waiting cost | No blind retry |
| Object reference expires before worker read | Worker input validation | Fail child or renew only through coordinator policy | No child provider charge | Safe reference renewal |
| Object digest mismatch | Worker input validation | Security failure; cancel root | No child provider charge | No |
| Provider result succeeds after root cancellation | Attempt reconciliation | Store suppressed late result and cost; never resume graph | Possibly | No |

### 17.1 Error envelope

```json
{
  "code": "child_budget_insufficient",
  "summary": "The root execution requires additional authorization before this child job can run.",
  "retryable": false,
  "caller_action": "top_up",
  "may_have_been_charged": false,
  "root_execution_id": "exec_123",
  "job_id": "job_456"
}
```

Internal diagnostics may contain richer cause chains under access control, but
public output stays redacted and stable.

## 18. Security and Trust Model

### 18.1 Trust boundaries

```text
untrusted or partially trusted:
  client payloads
  orchestrator proxy
  remote Roboflow runner
  child capability runner
  object references supplied by callers

trusted gateway boundary:
  coordinator
  funding ledger
  queue admission
  capability workers
  installed driver/profile code
  signer and SDK credential handling
```

The remote Roboflow runner is trusted to execute an approved workflow but is
not trusted with general account authority.

### 18.2 Lease requirements

The execution lease must be:

- scoped to one root execution;
- bound to one selected runner identity or ephemeral public key;
- limited to an immutable workflow digest;
- limited to approved child capability contracts;
- short-lived and renewable only while the root is active;
- revocable by root cancellation;
- replay-resistant;
- unusable as a signer, discovery, top-up, or general account credential.

### 18.3 Workflow safety

Only reviewed workflow definitions may run remotely. Validation must reject:

- unknown blocks or plugins;
- blocks that access arbitrary local files or processes;
- source or sink blocks outside the approved contract;
- undeclared child capabilities;
- dynamic imports or code execution;
- secrets embedded in workflow JSON;
- outputs capable of exposing runner-local paths or environment data.

### 18.4 Payload safety

Object fetchers must prevent SSRF and tenant crossing. Prefer gateway-owned
objects over arbitrary URLs. If remote URL inputs are supported, enforce scheme,
host/IP policy, DNS rebinding protection, redirects, content length, media type,
and download deadline.

### 18.5 Recursion prevention

Every child request includes a dependency chain. Admission rejects:

- a capability already present in the chain;
- a request beyond maximum depth;
- a workflow-execution capability invoked from another workflow-execution
  capability unless a later reviewed policy permits it;
- indirect cycles discovered from approved workflow manifests.

Runtime checks remain mandatory even when static manifests appear acyclic.

### 18.6 Tenant isolation

Queue partitions, object references, events, idempotency keys, and ledger rows
are all tenant-bound. A runner lease may access only objects and child results
for its root. Operators should assume job inputs and model outputs may be
sensitive and define encryption, retention, deletion, and access-audit policy.

## 19. Capacity, Backpressure, and Deadlock Risks

### 19.1 Outer runner retention

The v1 waiting model holds the outer Roboflow runner while child jobs execute.
This consumes capacity and may accrue metered cost. Each root therefore needs:

- maximum outer duration;
- maximum time waiting for funding;
- maximum time waiting in the child queue;
- maximum time per child provider attempt;
- maximum total child concurrency;
- heartbeat and orphan-detection deadlines.

### 19.2 Capacity cycles

A deadlock is possible when outer Roboflow runners and child capability runners
share one saturated capacity pool:

```text
all available runners occupied by waiting outer workflows
  -> each outer workflow waits for a child runner
  -> no child runner can start
```

Mitigations:

- separate advertised applications and reserved capacity pools;
- coordinator admission based on child-capacity availability;
- per-capability concurrency quotas;
- reject or delay new outer roots before paid reservation when required child
  capacity is unavailable;
- maximum child queue wait followed by deterministic failure;
- never allow an outer workflow to call its own capability.

### 19.3 Queue backpressure

The gateway must bound:

- queued jobs per root and tenant;
- in-flight provider calls;
- event backlog;
- result and object storage;
- worker lease duration;
- runner heartbeat rate;
- top-up waiting roots.

Overload should reject before paid outer work when predictable. Once an outer
workflow is running, overload errors must be explicit rather than allowing
indefinite paid waiting.

### 19.4 Durable workflow suspension

True suspension would let the outer runner release compute while a child job
runs and later resume the graph. Stock Roboflow currently owns in-memory graph
and block state and does not provide a general durable continuation contract.
A custom checkpoint engine would conflict with this repository's stock-host
boundary. It is therefore deferred unless upstream Roboflow exposes a supported
continuation API or a separately governed host is approved.

## 20. Streaming and Persistent Child Capabilities

V1 should begin with finite outer workflow execution and finite child jobs.
Persistent child capabilities require additional contracts:

- the gateway worker retains the SDK reservation and driver-owned stream;
- the delegated runtime receives normalized incremental events, not SDK
  sessions or sockets;
- runner-to-gateway flow control is explicit;
- root cancellation closes streams before outer release;
- ongoing funding is reserved for a bounded metered interval and refreshed only
  within the root maximum;
- top-up waiting cannot silently leave a paid stream active indefinitely;
- event replay distinguishes durable domain events from ephemeral transport
  controls.

A streaming child job may use:

```text
POST /jobs                 create and reserve
POST /jobs/{id}/items      send bounded item batches
GET  /jobs/{id}/events     consume normalized events
POST /jobs/{id}/finish     request protocol flush
POST /jobs/{id}/cancel     close without finish
```

This is a later phase. It must reuse reviewed streaming capability drivers and
must not expose raw provider connections to the remote runner.

## 21. Observability and Audit

Operational telemetry should answer:

- how long root validation, outer discovery, outer execution, child queueing,
  child discovery, authorization, provider work, normalization, and cleanup
  took;
- how much authorization was initially supplied, topped up, reserved,
  authorized, released, and left ambiguous;
- which safe capability, contract, workflow, block, and candidate identity
  digests participated;
- why each job was admitted, delayed, rejected, retried, or cancelled;
- whether the outer runner was waiting on queue, funding, or provider work;
- whether a user-visible result was delivered and acknowledged;
- whether any resource remains pending cleanup or settlement.

Recommended metrics include:

```text
roots_created_total
roots_completed_total
roots_charge_ambiguous_total
child_jobs_submitted_total{capability}
child_jobs_terminal_total{capability,state}
child_queue_wait_seconds
child_provider_seconds
outer_child_wait_seconds
funding_topups_total{mode,result}
funding_reserved_wei
funding_authorized_wei
runner_lease_failures_total
idempotency_conflicts_total
cleanup_failures_total{resource_type}
```

Logs and traces must redact credentials, signed object URLs, raw runner URLs,
payment material, and sensitive model inputs. Correlation uses root, job,
attempt, and safe candidate identity identifiers.

## 22. Availability and Recovery

The coordinator, ledger, queue, event store, and result store must recover from
process restart without repeating provider work.

Recovery scans should:

1. find roots in non-terminal states whose deadline or lease expired;
2. reconcile jobs with expired worker leases;
3. distinguish pre-authorization attempts from ambiguous post-authorization
   attempts;
4. requeue only provably safe attempts;
5. restore cancellation tombstones and timers;
6. notify reconnected runners and clients from durable event cursors;
7. finish cleanup and funding reconciliation before terminal root publication.

Control-plane high availability does not remove provider ambiguity. Durable
records must be committed before each irreversible boundary where possible:

```text
intent record
  -> signer/payment authorization
  -> provider request
  -> provider response
  -> normalized result
  -> terminal event
```

## 23. Suggested Deployment Shape

The proposal does not mandate vendors, but a practical initial deployment
needs:

- an authenticated HTTP API and coordinator service;
- a transactional database for root, job, attempt, lease, funding, and event
  records;
- a durable queue with visibility leases and dead-letter support;
- an object store for bounded media and large results;
- stateless capability workers with installed Gateway SDK, drivers, and
  profiles;
- remote Roboflow runner images pinned by digest;
- a secret manager available only to gateway workers and SDK configuration;
- metrics, traces, audit logs, and alerting.

A transactional outbox or equivalent is recommended between database state
and queue/event publication. Without it, a coordinator can commit job admission
but fail before publishing the queue message, or publish a message before the
funding reservation is durable.

## 24. Relationship to the Current Repository

This proposal can preserve most current boundaries if implemented as follows:

- The local `run` and `stream` commands remain unchanged.
- Native-only local workflows continue to bypass every Livepeer runtime.
- The remote runner uses stock `ExecutionEngine` or `InferencePipeline`; it
  does not implement a new graph engine.
- Existing Livepeer blocks keep calling `execute_capability()`.
- A separately packaged delegated runtime satisfies that block-facing contract
  inside the remote runner.
- Gateway-side workers reuse installed capability bundles, drivers, connection
  adapters, and the official Gateway SDK.
- Workflow JSON remains provider- and credential-neutral.
- The coordinator and funding ledger are gateway application components, not
  fields added to `RunLimits`.

However, adoption still changes product policy in material ways:

1. A Roboflow host becomes a remotely advertised Livepeer capability.
2. Livepeer blocks may delegate execution across a process boundary.
3. A gateway owns durable cross-capability root state and funding reservations.
4. The system introduces a child-job protocol and execution lease.
5. Composite pricing and top-up policy become public contracts.

Decision 021 currently prohibits alternate runtimes and broader session/workflow
platform behavior in the core, and `RunLimits` has a closed inventory. Before
implementation, a new decision must explicitly define the separate gateway
application boundary, authorize delegated runtime injection in the remote
runner, and govern the durable root funding ledger. Specifications 001, 004,
and potentially 005 must then be amended without weakening native passthrough
or the two current local stock hosts.

## 25. Development Plan

### Phase 0 - Decision and protocol review

- Decide whether remote workflow execution is a supported product capability.
- Adopt the trust boundary and prohibit credential delegation to runners.
- Select the initial funding source and top-up modes.
- Define public capability, execution, job, result, and error schemas.
- Amend governing decisions and specifications before product implementation.

Exit condition: approved ADR and versioned protocol draft.

### Phase 1 - Offline delegated-runtime tracer

- Implement an in-memory fake coordinator and delegated runtime.
- Run an approved finite workflow through stock `ExecutionEngine`.
- Convert one Livepeer block call into one fake child job.
- Return a normalized fake result and continue the graph.
- Prove native-only remote workflows create no child jobs.

Exit condition: stock workflow semantics and block outputs remain unchanged.

### Phase 2 - Durable root and child state

- Implement root, lease, job, attempt, event, and idempotency records.
- Add transactional admission and queue outbox.
- Add runner event cursors and reconnect behavior.
- Add cancellation tombstones and restart recovery.

Exit condition: fault injection cannot duplicate a logical child job.

### Phase 3 - Funding reservation and manual top-up

- Implement atomic initial funding and child reservations.
- Add manual top-up and bounded waiting state.
- Add fixed and seconds-based quote calculations.
- Fail closed on missing price or unavailable SDK spend controls.
- Expose safe authorization and ambiguity summaries.

Exit condition: parallel jobs cannot exceed the root authorization under race.

### Phase 4 - One real Gateway child capability

- Select one reviewed, finite, single-shot child capability.
- Execute it through the official SDK worker path.
- Prove credentials never reach the remote runner.
- Prove outer and child cleanup, cancellation, and charge-ambiguity handling.
- Keep live/paid execution manual and explicitly authorized.

Exit condition: one bounded end-to-end composite workflow succeeds with an
auditable authorization summary.

### Phase 5 - Remote Roboflow outer runner

- Package the pinned stock Roboflow runner application.
- Register an approved workflow offering with immutable digest.
- Add runner-bound execution leases and heartbeat.
- Invoke it through normal Gateway discovery and payment.
- Exercise one native step and one delegated child step.

Exit condition: the gateway executes a remote approved workflow without giving
the runner signer credentials.

### Phase 6 - Parallelism and production hardening

- Add bounded parallel child jobs and deterministic funding admission.
- Add tenant fairness, capacity protection, queue backpressure, and quotas.
- Add chaos tests for coordinator, worker, queue, object store, and runner
  failures.
- Add operational dashboards, reconciliation jobs, and incident playbooks.

Exit condition: fault and load tests preserve budget, idempotency, and cleanup
invariants.

### Phase 7 - Optional persistent child sessions

- Add only after finite execution is stable.
- Reuse reviewed streaming driver contracts.
- Add bounded item ingestion, event replay, ongoing funding, and exact-once
  close semantics.

Exit condition: one concrete persistent capability passes cancellation,
backpressure, funding, reconnection, and discontinuity tests.

## 26. Testing Strategy

### 26.1 Unit tests

- root and job transition legality;
- canonical request digests and idempotency conflicts;
- lease scope, expiration, revocation, and runner binding;
- dependency-cycle and nesting rejection;
- fixed and metered reservation calculations;
- top-up arithmetic, limits, races, and expiration;
- error redaction and charge-possibility mapping;
- result-contract version validation.

### 26.2 Contract tests

- native-only remote workflow creates no child job;
- mixed remote workflow injects exactly one delegated runtime;
- workflow JSON contains no gateway or queue fields;
- gateway workers use the single approved runtime/provider factory path;
- runner packages contain no signer credentials;
- caller and runner event replay is stable and ordered;
- provider metadata cannot overwrite domain output;
- terminal cleanup is idempotent.

### 26.3 Integration tests

- loopback outer runner plus child capability worker;
- duplicate HTTP submission and duplicate queue delivery;
- coordinator crash around admission/outbox commit;
- worker crash before and after authorization;
- event-stream disconnect and cursor replay;
- manual top-up success, rejection, and expiration;
- parallel jobs contending for insufficient funding;
- caller cancellation during discovery, authorization, provider execution,
  normalization, and result storage;
- runner heartbeat loss and orphan cleanup;
- object reference expiration and digest mismatch.

### 26.4 Paid/live tests

Paid tests remain explicit manual operations. They must use:

- one approved workflow and one reviewed child capability;
- an exact caller-declared native ceiling;
- bounded timeouts and job count;
- a fresh safe discovery observation;
- no automatic top-up in the first proof;
- post-run authorization and settlement reconciliation;
- no model-container startup from tests or product code.

## 27. Operational Alerts

Alert conditions should include:

- roots stuck in `COMPLETING` or `CANCELLING`;
- jobs stuck after authorization without a terminal result;
- repeated `CHARGE_AMBIGUOUS` outcomes;
- funding ledger invariant violation;
- negative or over-limit available authorization;
- expired worker leases with post-authorization attempts;
- runner heartbeat loss above threshold;
- child queue age approaching outer billing or root deadlines;
- cleanup failures for SDK sessions or retained streams;
- event outbox lag;
- object retention beyond policy;
- unusual top-up frequency or amount;
- recursion or lease-replay attempts.

Runbooks must distinguish safe infrastructure replay from forbidden provider
replay after an ambiguous paid attempt.

## 28. Open Decisions

The following questions must be resolved before implementation:

1. What is the first public outer capability and stable input/output contract?
2. Are workflows mapped one-to-one to capabilities, or are multiple immutable
   workflow offerings allowed behind one contract?
3. What public mechanism binds an execution lease to the selected runner
   identity without exposing replayable authority to the orchestrator proxy?
4. Which service owns the root funding source: caller account, gateway balance,
   per-root signer authorization, or operator-funded composite pricing?
5. Is outer runner waiting time billed, discounted, or fixed-price?
6. Which price units are supported in v1?
7. Is unpriced child execution prohibited entirely in v1?
8. How long may a block wait for manual top-up before failing the graph?
9. Can a workflow handle a child budget failure through ordinary branching, or
   does any budget failure terminate the root?
10. What is the maximum child concurrency and job count per root?
11. Which durable queue, database, and object-store guarantees are required?
12. How is authoritative charge clearance obtained after an SDK or worker
    failure?
13. What result and object retention policy applies to sensitive media?
14. How are workflow and driver versions rolled forward without breaking active
    roots?
15. Can an outer runner be selected only when required child capacity is also
    available?
16. Which component produces the final user-facing aggregate cost statement?
17. What legal and operational obligations follow if the gateway holds a
    pre-funded balance?
18. When, if ever, are persistent child capabilities admitted?

## 29. Recommended Initial Product Slice

The smallest useful and safe slice is:

```text
one approved finite outer workflow
  + one stock/native Roboflow step
  + one finite Livepeer child block
  + one gateway coordinator
  + one durable queue
  + one manual initial funding authorization
  + top-up disabled
  + maximum nesting depth 1
  + no arbitrary workflow JSON
  + no persistent sessions
  + no automatic provider retry after authorization
```

This slice proves the architectural value: a remote Roboflow runner can compose
a Livepeer capability without holding Gateway credentials or an independent
wallet. Pricing, cancellation, idempotency, and output normalization are still
exercised end to end.

Manual top-up should be the next funding feature, followed by bounded parallel
children. Automatic pre-authorized top-up and persistent child sessions should
remain later features because they multiply both financial and lifecycle risk.

## 30. Acceptance Criteria for an Adopted Design

An implementation is not complete until it proves:

- the remote runner contains no Gateway signer or discovery credential;
- all child jobs are authorized under one gateway-owned root limit;
- parallel admission cannot exceed that limit;
- duplicate submission and queue delivery cannot duplicate logical work;
- post-authorization ambiguity never triggers an unsafe automatic retry;
- native-only remote workflows submit no child jobs;
- stock Roboflow remains the graph execution engine;
- workflow JSON remains portable and free of queue/provider policy;
- invalid contracts, leases, recursion, and insufficient funding fail closed;
- manual top-up admits the original job once and only once;
- cancellation reaches queued jobs, workers, child sessions, the stock host,
  and the outer runner;
- every retained provider resource closes exactly once;
- safe results preserve domain/provider namespace separation;
- restart recovery does not lose admitted jobs or repeat paid attempts;
- public output never exposes credentials, raw payment material, signed object
  URLs, or protected runner identity data;
- live paid calls remain explicit and bounded.

## 31. Planning Summary

The proposed gateway work queue makes nested Livepeer capability use coherent:

```text
remote Roboflow owns workflow execution
gateway owns durable composition and funding
workers own capability protocols and provider access
Livepeer network owns runner discovery, proxying, and paid execution
```

The strongest benefit is unified authority: the caller approves one root
execution, while the gateway enforces one deadline, cancellation policy, and
funding maximum across outer and child work. The strongest risks are payment
ambiguity, held outer-runner capacity, durable-state correctness, authorization
delegation, and operational complexity.

The design should proceed only as a separately governed gateway application
with a small finite tracer first. It should not be introduced as an incidental
extension to the existing in-process `LivepeerRuntime` or as queue fields in
portable workflow JSON.

## 32. References

Repository architecture:

- [Runtime Convergence Specification](../specifications/001-gateway-sdk-block-runtime-refactor.md)
- [Stock Roboflow InferencePipeline Specification](../specifications/003-stock-inference-pipeline.md)
- [Streaming Capability Sessions Specification](../specifications/004-streaming-capability-sessions.md)
- [Synchronized Media Ingress Specification](../specifications/005-synchronized-media-ingress.md)
- [Decision 021 - Runtime Convergence](../../decisions/021-runtime-convergence.md)
- [Decision 026 - Gateway SDK Connection Adapters](../../decisions/026-gateway-sdk-connection-adapters.md)
- [Decision 028 - Stock InferencePipeline Host](../../decisions/028-stock-inference-pipeline-host.md)
- [Decision 029 - Streaming Capability Sessions and Media Coordination](../../decisions/029-streaming-capability-sessions-and-media-coordination.md)

Livepeer runner and discovery context:

- [go-livepeer live-runner architecture and protocol](https://github.com/livepeer/go-livepeer/blob/master/doc/live-runner.md)
- [go-livepeer remote signer and aggregated discovery](https://github.com/livepeer/go-livepeer/blob/master/doc/remote-signer.md)
- [Livepeer runner application examples](https://github.com/livepeer/runner-app-examples)
