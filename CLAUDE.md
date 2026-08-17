# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Repo Is (Post-Convergence)

`livepeer-workflow-kit` is the canonical Livepeer Agent Media product repo: a
Roboflow Workflows plugin (`roboflow_livepeer_blocks/`), the merged
`livepeer_roboflow/` platform (packs, schemas, capability broker, supervised
session runtime, templates and CLI), the `meeting-memory` workflow pack, agent
skill, provider adapters, and ingest services. Product direction is governed by
`../proposal/livepeer-agent-media-roadmap.md`; the workspace-level map is in
`../CLAUDE.md`. When a user invokes the workflow skill, follow `AGENTS.md`
(it routes to `skills/livepeer-workflow-construction/SKILL.md` and its Intake
Gate).

## Gateway SDK Primary M5 Offline Readiness Boundary

M0/M1/M2 remain accepted. M2 uses SDK 1.x public `runner_selector`,
`call_runner`, `LiveRunnerInstance`, `LiveRunnerCallResult`, and
`LiveRunnerSession` primitives behind the provider-neutral boundary. The kit
and packaged plugin require Python 3.12. The default installation includes
stock Inference, official `livepeer-gateway>=1.0,<2`, and dotenv; no hidden
extra or separately staged Inference wheel is part of the public path.

The preferred `LIVEPEER_GATEWAY_TOKEN` is parsed only by the official public
`livepeer_gateway.parse_token` API and expanded only in memory. Parsed
`signer_headers=None` is a valid empty mapping. Decomposed compatibility keeps
signer headers separate from
`LIVEPEER_GATEWAY_DISCOVERY_HEADERS_JSON`; conflicting credential origins fail
closed. When no discovery URL is explicit, only the official SDK may attach
signer headers to the signer-origin `/discover-orchestrators` route, never an
independent discovery origin or application.

`doctor --provider gateway_sdk --json` has five states: `not_configured`,
`configured_unverified`, `discovery_ready`, `execution_ready`, and
`externally_blocked`. SDK/Python blockers take precedence over absent config.
Only `--network-discovery` permits read-only discovery; doctor never selects a
runner or performs application, reservation, payment, or model work. Run
`python3 gates/gateway-sdk-primary/run_m1.py --json` for the M1 gate.

The M2 gate is `python3 gates/gateway-sdk-primary/run_m2.py --json` on Python
3.12 with official SDK 1.0.0. It uses ephemeral loopback protocol fixtures and
inert 402 data only. Product paid retries and provider fallback are zero;
single-shot never fabricates cleanup, and fixed-price reserved paths await
`session.aclose()` once on every terminal path. Metered reserved sessions fail
closed with `sdk_reserved_metered_primitive_unavailable`: SDK 1.0 lacks a
single public exact-candidate/zero-additional-challenge/session-funding
primitive. Public `LivePaymentSession.run_payments()` pieces may be composed by
a later product-owned lifecycle; M2 does not do so and uses no private fields.
Decision 014 now defines the native budget and leaves product-owned metered
funding at the M6 boundary.

M3 implements only the direct `text.completion` canary. The typed profile maps
one bounded prompt to the reviewed OpenAI chat-completion application contract,
never from a model-name heuristic: prompt <=256 UTF-8 bytes, `max_tokens` 1..16
(default 1), temperature 0..2, `stream=false`, one operation, timeout <=30
seconds, zero product/SDK additional challenge retries, and no fallback.
Successful JSON is normalized to text, optional finish reason/token usage,
operation count, raw JSON/hash, and the existing authoritative M2 provider,
payment, and session metadata. Unknown, streaming, oversized, multi-choice,
malformed/non-chat, or control-shaped output fails closed. The persisted raw
document is defined before hashing, so `data.raw_sha256` and
`provider_metadata.response_sha256` are independently recomputable from it.
Runner application claims are quarantined; selected discovery identity remains
authoritative. Static compatibility plus credentials stays
`compatible_unverified` and non-executable until a fresh exact read-only route
observation. CLI redaction preserves only shape-valid known token counters,
schema, and bounds; generic token suffixes, credential keys/passphrases, and
header containers are redacted across separator/case/acronym variants.
Observation freshness is locally derived from a timezone-aware capture time
using an inclusive 300-second maximum age and 30-second future-skew allowance;
supplier `fresh=true` is necessary but insufficient. Sanitized M0 canary,
inspection, and reviewed-contract JSON ship as package data. M4 consumes the
reserved identity as exactly one registered `livepeer_text_completion@v1`
block. Its builder/golden and `run --workflow` surface use standard Roboflow
inputs/selectors, validate declared typed JSON inputs/provider/budget through
installed stock Roboflow before provider construction, delegate to the M3
adapter, and persist secret-free deterministic run hashes/events/artifacts.
M3's former fresh-route rule is historical and is not a Decision-020
execution prerequisite. The public `--recorded-local --provider runner --max-cost-usd 0`
path uses the shipped deterministic fixture and is recorded, non-paid, and
T2-ineligible; it never substitutes for production. Run
`python3 gates/gateway-sdk-primary/run_m4.py --json`; it is offline T0/T1-only.

M5 is the bounded one-block text-completion canary. Decision 020 makes
production execution `run --workflow ... --provider gateway_sdk
--max-price-wei INTEGER`, where the integer is the required command-wide native
authorization budget. SDK discovery order, candidate iteration, challenges,
signer refresh, and metered ticks retain official SDK behavior. One exact
ledger spans every signer request and candidate and rejects only the next
over-budget tick before signer I/O. USD actual remains unknown without
authenticated PymtHouse usage. Historical doctor/identity/clearance artifacts
are not run inputs. General composition is a later ladder; M6 has not started.

Every future review prompt must include `docs/review-contract.md` verbatim.

## Setup and Commands

```bash
python3 -m pip install -e .
python3 -m pip install -r docker/requirements.workbench.txt
# The CLI auto-loads the nearest project .env; explicit environment values win.

# validation set (README "Validation")
python3 -m compileall -q livepeer_roboflow roboflow_livepeer_blocks scripts tests
python3 -m pytest -q tests workflow-packs
python3 -m livepeer_roboflow capabilities --json
python3 -m livepeer_roboflow build meeting-memory-av --output /tmp/meeting-memory.json --json
python3 -m livepeer_roboflow validate meeting-memory --json
bash -n docker/entrypoint.sh
docker compose config --quiet
python3 gates/phase-1/run.py --json
python3 gates/phase-2/run.py --json
python3 gates/phase-3/run.py --json
python3 gates/phase-4/run.py --json
python3 gates/phase-5/run.py --json

# tests
python3 -m pytest -q tests/                      # full suite
python3 -m pytest -q tests/test_block.py -k name # single test

# ingest service (VDO/WebRTC on 9443 + RTMP on 1935) — Docker path
docker compose up -d livepeer-ingest
# or native bridge only
python3 scripts/run_vdo_signaling_bridge.py --host 0.0.0.0 --port 9443

# run a workflow session natively
python3 scripts/run_workflow_session.py workflow.json \
  --run-id run-001 --source-preflight wss://localhost:9443 --runtime-param source=auto
```

## Architecture

- **Blocks** (`roboflow_livepeer_blocks/block.py`): 16 standard Roboflow
  `WorkflowBlock`/`WorkflowBlockManifest` classes with
  `Literal["roboflow_livepeer_blocks/<name>@v1"]` types, loaded through
  `__init__.load_blocks()` via `WORKFLOWS_PLUGINS=roboflow_livepeer_blocks`
  (`WORKFLOWS_PLUGIN_ONLY_CORE=true`). The block interface layer is vanilla
  Roboflow; Livepeer complexity lives in supporting modules the blocks call
  (`streaming.py`, `true_streaming.py`, `ingest.py`, `local_ingest.py`,
  `vdo_signaling_bridge.py`, and the `*_client.py` transports).
- **Providers** (`providers.py`): `LivepeerModulesProvider` is the `endpoint`
  adapter — `X-API-Key` against Cloudspe/LOC `/v1/capabilities` and
  `/v1/routes`; fail-fast if `LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY` is unset.
  `gateway_sdk` is the signer/session production path. The explicit `runner`
  provider consumes `runners.toml` for bounded T0/T1 self-hosted development;
  it performs no payment or settlement and is always T2-ineligible
  (Decision 010).
- **Authoring** (`authoring.py`): deliberately thin `WorkflowBuilder`
  (inputs/steps/outputs → Roboflow workflow JSON) with structural
  `validate_workflow_dict()`. It imposes no topology — block choice comes
  from the skill/agent.
- **Skill** (`skills/livepeer-workflow-construction/`): setup-wizard skill
  with an Intake Gate; six reference docs cover source diagnostics, the block
  catalog, authoring surface, provider discovery, runtime and artifact
  contracts. Honor the Intake Gate — do not choose capture source, backend,
  or credentials for the user.
- **Phase 2 runtime boundary**: video uses the stock installed Roboflow
  `InferencePipeline` with source-agnostic `WorkflowImage` JSON. Audio remains
  outside the graph in the supervised session runtime, which owns PCM
  consumption and the shared A/V lifecycle and timebase. `resolve_source` is a
  first-class runtime API and CLI surface for Tier 1/2/3 adapters.
- **`references/`** holds vendored `roboflow-inference` and
  `raspberry_ninja` compatibility trees. Never edit or bulk-search them.
  Adding `references/roboflow-inference` to `PYTHONPATH` is a
  compatibility-only diagnostic path, not authoritative installed-stock/full
  vanilla proof.

## Phase 3–5 Agent, Flagship, and Ecosystem Surface

- Phase 3 established `plugins/livepeer-agent-media/` as the installable agent
  plugin. Its bundle
  contains the workflow-construction skill, CLI launcher, and packaged wheel;
  an evaluator must be able to use that artifact with no repo checkout.
- Finite CLI commands emit the stable `livepeer.cli.v1` envelope. Following
  events emits `livepeer.cli.event.v1` NDJSON. The verb inventory is the
  future MCP tool list, but the MCP server is explicitly deferred.
- `example-workflows/` contains portable source-agnostic goldens for screen
  understanding and meeting-memory A/V. `meeting-memory` remains the
  live-session technical demo; **Auto-Clipper is the Phase 4 flagship**.
- The plugin also contains the `livepeer-auto-clipper` skill. The
  `auto-clipper` pack selects the registered `auto-clipper@v1` runtime recipe:
  stock Roboflow processes the portable image graph, while the supervised
  runtime owns finite-source materialization, real word timestamps, bounded
  Qwen ranking, local 9:16 rendering/captions, artifacts, search, and a
  publish-ready manifest. No external publishing occurs without approval. Both
  provider paths also emit a required, checksummed `execution_proof` artifact
  (`schemas/artifacts/execution_proof.v1.json`,
  `result_field=execution_proof_json_path`, `on_missing: fail`) carrying
  provider-level and per-stage provenance (recorded vs real, tier, payment,
  units, cost, job/work ids, bounded extracted-frame vision hashes/dims) on the
  status/artifact product surface (Decision 011). The image block fails closed on
  any failed/error/invalid remote capability result (it requires a positive
  success status and genuine remote usage/result evidence before attaching local
  model-input proof), so a broken self-hosted runner or paid endpoint halts the
  session before any execution_proof or final artifacts are produced.
- Optional recipe tuning uses generic declared scalar
  `--input KEY=JSON_VALUE` arguments; no Auto-Clipper-only global CLI verb or
  MCP server is introduced.
- Foundation discovery is the preferred catalog source for `capabilities` and
  `search` when configured. The CLI validates
  `livepeer.discovery.search.v1`, then explicitly falls back to LOC/local
  catalog data if Foundation is unavailable; discovery never silently changes
  the requested execution provider.
- `roboflow_livepeer_blocks/storyboard.py` registers a portable,
  source-agnostic Storyboard block. The
  `storyboard-approved-recipe` golden requires explicit execution approval,
  never auto-confirms Storyboard's separate cost gate, hands
  `awaiting_confirmation` back to the caller, and performs no external
  publishing.
- `gates/phase-5/run.py` cumulatively checks Foundation discovery, Storyboard,
  release-prep artifacts, MCP deferral, and all earlier gates.
  `release/phase-5/` contains approval-ready drafts only: no external
  publishing or final product-name selection has occurred.
- Phase 5 T2 requires a deployed public Foundation health/search/resolve run
  with every declared resource hash and dynamic freshness verified, plus one
  bounded real Storyboard block execution. Example evidence never passes;
  neither authoritative live evidence file exists yet.
- Auto-Clipper's live T2 proof is open: the first bounded run timed out after
  900 seconds in the canonical paid vision data plane after one materialized
  source and one sampled frame, with no artifacts and unknown
  charge/settlement. Its historical `.failed.json` is not passing evidence;
  do not retry or relabel it.
- The inherited live `gateway_sdk` parity sub-gate remains blocked on
  human-provisioned signer credentials. No roadmap MCP trigger is present in
  Phase 5, so the skill plus stable JSON CLI remains the agent API and MCP is
  deferred.

## Known State (post-convergence)

- `livepeer_roboflow/`, `workflow-packs/meeting-memory/`, graph templates,
  exported schemas, task-named blocks, and `livepeer-roboflow` are merged here.
  The `../livepeer-roboflow*` trees are predecessor/reference worktrees, not
  product entrypoints.
- Capability bindings from `runners.toml` are consumed by execution, events and
  descriptor session ids are runtime-owned, budgets actively supervise/cancel
  execution, and artifact requirements have pack-declared fail/degrade policy.
- Diagnose remote runner failures with
  `docs/operations/remote-runner-outages.md`; only the GPU-host operator
  redeploys a canonical model runner.
- When the Livepeer data plane is unavailable, `analyze --provider runner`
  may exercise one small image against an explicitly started, already-running
  self-hosted service. Product code and gates never launch it, and its
  development evidence under `gates/development/` cannot satisfy a phase gate.
- Decision 011 extends `--provider runner` to the full `auto-clipper@v1`
  recipe as an explicit T1 development path. Transcription and ranking are
  deterministic, clearly-synthetic recorded providers
  (`livepeer_roboflow/auto_clipper/recorded.py`) with model-shaped synthetic
  (not model-returned) word timestamps, stamped
  `recorded=true`/`testing_tier=T1`/`t2_eligible=false`, zero cost, no paid ids.
  Vision is NOT recorded: the graph makes one real self-hosted call over a
  single locally extracted frame (≤512 px/≤1 MiB, via `extract_preview_frame`),
  stamped `recorded=false` and accepted fail-closed only when the real usage
  proves one image unit, `max_total_units=1`, no video upload, zero cost, no
  paid ids, valid distinct `extracted_frame_sha256` and `model_input_sha256`
  (never equated — stock decode/re-encode makes the bytes differ), and
  model-input dimensions equal to the extracted frame within 512 px/1 MiB.
  `SessionRuntime` binds the provider-declared `vision.screen_understanding` task
  from `runners.toml` for `runner` (catalog-owned/unbound for
  `endpoint`/`gateway_sdk`) so the stock workflow gets URL/capability/offering.
  Per Decision 009 that one-extracted-frame vision input is used on BOTH
  `endpoint` and `runner`; the full recording is never sent to vision (endpoint
  payment/metadata otherwise unchanged). It produces real local captioned 9:16
  clips, lets a repo-less T3 evaluator finish Auto-Clipper without the data
  plane, and never satisfies paid T2. `gateway_sdk`/unknown are rejected with no
  fallback. `doctor --provider runner` requires the real
  `vision.screen_understanding` binding (dead vision → red) and treats recorded
  transcription/ranking as advisory.
- Decision 012 separately extends meeting-memory for finite sources under
  explicit `runner`. The runtime consumes the existing PCM fanout tap once,
  writes one WAV through EOF on the shared timebase, and makes one genuine,
  non-recorded bounded CPU transcription call. The mode is
  `bounded_http_at_eof`, self-hosted, no-payment, zero-cost, T1, and
  T2-ineligible; it requires success, genuine model identity, explicit finite
  segment/word timing, and never synthesizes timing or falls back. Durable
  transcript/search rows use canonical media timing and de-duplicate the
  mirrored event lists. Fast video completion waits for audio EOF plus the
  bounded response; cancellation terminates and reaps the bounded HTTP child
  before stopping audio/video/source. Explicit `endpoint` audio without its
  API key fails closed rather than using a direct runner WebSocket. Live
  sources still require real streaming. `--max-cost-usd 0` is runner-only and
  production providers reject it as a usage error.
- `gates/phase-1/run.py` is the authoritative Phase 1 gate. The current LOC
  catalog exposes no compatible image-understanding offering, so the
  model-agnostic, image-first paid proof is explicitly blocked and no paid
  vision call was attempted. A separate one-second, one-unit Whisper smoke
  proves the endpoint and settlement path only; it cannot substitute for the
  full meeting-memory T2 evidence and does not confirm the required account
  hard spend cap.
- `gates/phase-2/run.py` is the cumulative Phase 2 gate. Its vanilla proof must
  run the exact canonical workflow through an installed stock
  `InferencePipeline` outside any Roboflow checkout and without the reference
  checkout on `PYTHONPATH`; no fork/reference edit or import counts.
  The gate also requires live session identities for one source in every
  ingest tier; local adapter/MediaMTX evidence does not substitute for those
  Tier-2/Tier-3 real-network sessions.
- `gates/phase-3/run.py` validates the stable CLI, goldens, bundled plugin,
  installed wheel, live T2 CLI evidence, and environmentally isolated T3
  evaluator evidence while rerunning the earlier gates.
- `gates/phase-4/run.py` adds Auto-Clipper T2/T3 validation; the canonical
  vision data-plane timeout above keeps its live T2 requirement open.
- `gates/phase-5/run.py` adds Foundation discovery, the Storyboard
  block/golden, and release-preparation contracts while inheriting every
  earlier blocker.
- Legacy in-graph media source block implementations are compatibility
  surfaces, not the canonical Phase 2 graph. Do not build new functionality
  on them.
- `meeting-memory` is a workflow pack and the live-session technical demo.
  **Auto-Clipper is the roadmap's Phase 4 flagship.**
- Live WebRTC capture does not work in sandboxes (no STUN/TURN/UDP). Test
  with file sources or ffmpeg-published RTMP instead.
