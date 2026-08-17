# Decision 011 — Recorded-Provider `runner` Execution of the Full Auto-Clipper Recipe

## Context

Decision 010 introduced the explicit `runner` development provider, but scoped
its initial surface to *bounded direct image understanding* (`analyze --provider
runner`, one image, one unit). The full Auto-Clipper session recipe therefore
rejected `runner` outright: any provider other than `endpoint` raised
`InputValidationError: ... no fallback is allowed`.

That left a real gap. A repo-less blind evaluator (Phase 4 T3), correctly
instructed to make no paid calls and to prefer `runner`, could walk the entire
product surface — `capabilities`, `search --provider runner`, `resolve-source`,
`doctor --provider runner`, `run-session --provider runner` — and still fail at
the recipe's provider gate. The captured failure evidence shows exactly this:
`run-session auto-clipper --provider runner` returning
`Auto-Clipper requires explicit provider='endpoint'`. The Phase 4 T3 gate
already accepts an `execution_provider: "runner"` result when it is
`execution_testing_tier: "T1"` and `paid_execution: false`; only the recipe
could not produce one.

There is no way to transcribe, rank, or run paid vision for an arbitrary
recording without the Livepeer data plane. But the *shape* of the work — one
source materialization, model-timestamped words, bounded moment ranking, one
bounded sampled frame, local 9:16 rendering, checksummed manifests, an
approval-gated publish handoff — can be exercised end to end with recorded
capability providers and a single self-hosted vision call. That proves the
recipe, render, manifest, search, and handoff pipeline while remaining honest
about what it does not prove.

## Options

1. Leave `runner` rejected by the recipe; keep it a single-image direct path
   only. The blind evaluator can never complete Auto-Clipper without the paid
   data plane.
2. Fabricate a "T2-like" runner result (fake job/work ids, non-zero cost) so the
   evaluator appears to succeed. Dishonest; forbidden.
3. Extend the explicit `runner` provider to drive the full Auto-Clipper recipe
   using deterministic, clearly-synthetic **recorded** transcription and ranking
   plus one real self-hosted vision call over a locally extracted bounded frame,
   mechanically T1 and never T2-eligible.

## Choice

Choose option 3.

- `endpoint` remains the paid production path and is unchanged. `gateway_sdk`
  and any unknown provider are still rejected by the recipe with no fallback.
- `runner` is accepted by `auto-clipper@v1` as an explicit, non-paid **T1**
  development path. It performs no discovery, reservation, payment, or
  settlement, and never silently falls back to or from another provider.
- **Transcription and ranking are recorded providers**
  (`livepeer_roboflow/auto_clipper/recorded.py`): deterministic and obviously
  synthetic. Their word timestamps are **model-shaped synthetic** timestamps
  (evenly spaced, strictly monotonic, bounded inside the source's ffprobe
  duration) — they are not model-returned. Ranking selects and scores
  already-bounded candidates. Captions rendered from these words are placeholder
  text. These recorded results are stamped `provider=runner`,
  `execution_mode=self_hosted`, `payment_handling=none`, `testing_tier=T1`,
  `t2_eligible=false`, **`recorded=true`**, zero cost, no paid identifiers.
- **Vision runs for real** and is **not** recorded. The portable graph calls the
  explicit already-running self-hosted binding over exactly **one locally
  extracted frame**, decoded from the single materialized source (no second
  upstream open), bounded to ≤512 px per side and ≤1 MiB, and passed as the
  graph's only visual input. Per Decision 009 this single-extracted-frame vision
  input applies to **both** the paid `endpoint` path and the `runner` path; the
  full recording is never sent to vision. Product code and gates never start the
  vision container.
- The runner vision result is **fail-closed**: it is stamped
  `provider=runner`, `execution_mode=self_hosted`, `payment_handling=none`,
  `testing_tier=T1`, `t2_eligible=false`, **`recorded=false`**,
  `input_kind=extracted_frame`, with the real capability/offering preserved —
  **only if** the real workflow usage proves exactly one image operation/unit
  (`actual_units=1`, `max_total_units=1`), no video upload, an image input, zero
  cost, no paid `job_ids`/`work_ids`, a valid extracted-frame SHA-256 and a valid
  reported `model_input_sha256`, and model-input dimensions that **equal** the
  extracted frame's dimensions within the 512 px / 1 MiB bound. Otherwise the run
  raises and stops. Units, hashes, dimensions, and metadata are never synthesized
  on top of missing or invalid usage.
- Two SHA-256s are recorded **distinctly and never equated**:
  `extracted_frame_sha256` (the local JPEG handed to the pipeline) and
  `model_input_sha256` (the authoritative hash the workflow reports for the bytes
  actually sent to the model). They legitimately differ because stock
  `InferencePipeline` decodes the JPEG and the block re-encodes the numpy frame,
  so byte identity is **not** required or claimed; the equal-dimensions +
  512 px/1 MiB bound is the binding proof that the model saw the one extracted
  frame.
- **Proof origin** (`roboflow_livepeer_blocks/image_blocks.py`): stock Florence
  self-hosted execution reports only coarse usage
  (`images`/`operations`/`work_units`). The canonical block boundary therefore
  enriches the emitted workflow `usage` after it writes the exact file handed to
  the analyzer — computing the authoritative `model_input_sha256`, byte size,
  width/height, and frame index, and (for `runner`) normalizing
  `actual_units=1`/`max_total_units=1`/`jobs_opened=0`/empty job/work
  ids/`cost_usd=0`/`model_input_kind=image`/`video_uploaded_to_model=false`.
  Real paid endpoint/gateway job/payment/cost fields are preserved and never
  overwritten; only missing provenance is backfilled. `_workflow_vision_usage`
  reads this enriched row; it is not changed to synthesize anything.
- **Fail-closed at the capability boundary.** Providers convert an
  unreachable/timeout/HTTP/invalid remote call into a `status=failed`,
  `usage={}` envelope rather than raising. The block therefore validates the
  remote result **before** attaching any local model-input provenance: it
  requires a positive success status, no error payload or failure event, and
  genuine remote usage/result evidence (real `work_units`/`operations`/`images`/
  `actual_units` or a non-error result), and otherwise raises
  `CapabilityProviderError`. This fails the workflow/session before any
  `execution_proof` or final artifacts are produced, so a broken self-hosted
  runner or paid endpoint can never be normalized into a successful bounded
  operation. Local frame hashes/dimensions are input provenance only, never
  evidence of execution success; `usage_metadata_present` is set only after a
  validated success.
- **Durable `execution_proof` artifact.** Provider-stage provenance previously
  lived only in the internal `workflow-result.json`, so the status/artifact
  product surface could not prove it. Both the endpoint and runner recipe paths
  now emit a checksummed `execution_proof` JSON artifact
  (`schemas/artifacts/execution_proof.v1.json`, packaged via the existing
  `schemas/artifacts/*.json` data-files glob) before `_runtime_result` returns.
  It carries `schema_version`, provider-level execution metadata, source
  materialization count, and per-stage (vision/transcription/ranking) provider,
  capability, offering, execution_mode, payment_handling, testing_tier,
  t2_eligible, recorded flag, request/operation/actual units, cost, job/work ids,
  transcription `timestamp_source`, ranking `input_timestamp_source`, and the
  bounded vision extracted-frame provenance (`input_kind=extracted_frame`, both
  distinct hashes, dimensions, bytes, `video_uploaded_to_model=false`). The
  runner proof shows vision `recorded=false` with transcription/ranking
  `recorded=true` and all-zero paid metadata/cost; the endpoint proof preserves
  real paid job/payment/cost fields. It is a required Auto-Clipper artifact
  (`result_field=execution_proof_json_path`, `on_missing: fail`), so a session
  that cannot produce it fails closed.
- **Binding policy** (`SessionRuntime`): `vision.screen_understanding` is declared
  `binding: provider`. For `endpoint`/`gateway_sdk` it stays catalog-owned and
  unbound in the runtime. For `runner` the runtime resolves it from `runners.toml`
  and carries its URL/capability/offering/model_id into the stock workflow init
  parameters (provider-aware `_bindings_from_broker`, no env fallback and no
  hardcoded Florence values). Recorded transcription and ranking remain unbound.
- `doctor --provider runner` distinguishes real from recorded capabilities: the
  real `vision.screen_understanding` binding is **required** and gates the
  diagnosis (a dead or unreachable vision binding makes `doctor` fail; the
  explicit reachable Florence override makes it pass), while the recorded
  transcription and ranking capabilities are **advisory** and their absent
  runner bindings do not fail the guided flow. The bounded run remains the real
  check.

## Consequences and verification

- A repo-less agent can complete Auto-Clipper end to end without the paid data
  plane and without paid calls, producing real local captioned 9:16 clips,
  manifests, events, search, and an approval-gated handoff. This satisfies the
  Phase 4 T3 gate's existing `runner`/T1 branch.
- It **never** satisfies the Phase 4 paid T2 requirement. `endpoint` remains the
  sole proof of catalog compatibility, network routing, payment, settlement, and
  a roadmap phase exit. Recorded runs prove adapter, recipe, render, manifest,
  search, and handoff behavior only.
- The self-hosted Florence service is used only for later live T1 evidence, and
  is started explicitly by an operator outside the test/gate path. Unit tests
  inject or stub the vision graph and never start a container.
- This is a development-provider scope extension, not a production expansion. A
  future production provider still requires a separate decision.

## Governing text amended

- `../proposal/livepeer-agent-media-roadmap.md`: provider layer, T1 boundary,
  Auto-Clipper flagship, and cross-cutting decisions.
- `../proposal/livepeer-agent-media-product-spec.md`: development-provider scope
  and Auto-Clipper recipe provider handling.
- `../proposal/livepeer-agent-media-product-overview.md`: architecture and
  development/T1 boundary.
- `CLAUDE.md`, `AGENTS.md` (kit) and `../CLAUDE.md`, `../AGENTS.md` (workspace):
  orientation for the recorded `runner` Auto-Clipper path.
