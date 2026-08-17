# Livepeer Agent Media — Canonical Product Repo (Post-Convergence)

When the user asks to use the Livepeer workflow skill, read this file first:

```text
skills/livepeer-workflow-construction/SKILL.md
```

Follow that skill's **Intake Gate** before inspecting repo files, authoring scripts, materializing workflow JSON, or running workflows. If the user has not specified the capture app/source mode, processing backend, or required provider credentials, ask the skill's compact setup wizard question and wait.

Do not choose browser/VDO, OBS/RTMP, Livepeer/Cloudspe, or self-hosted runners on the user's behalf unless the prompt already gives enough information to infer that choice.

Provider credentials are loaded automatically from the nearest project `.env`
(see `.env.example`) without overriding explicit environment values. If it
exists, use it instead of asking the user for a key. Never commit, print, echo,
or persist the value.

For repo architecture, commands, and current state, see `CLAUDE.md`. Product direction is governed by `../proposal/livepeer-agent-media-roadmap.md`.

The product entrypoint is the stable-JSON `livepeer-roboflow` CLI. Phase 3
packages that CLI and this skill together as the installable
`plugins/livepeer-agent-media` artifact. A worker report is not a gate result;
run the cumulative executable gate for the phase being evaluated.

## Gateway SDK Primary M5 Offline Readiness Status

M0/M1/M2 remain accepted. M2 replaces the pre-1.0 call/session transport
with SDK-1.x-native discovery, single-shot, fixed-price reservation, result
normalization, zero product retries, budget preflight, and no fallback. The kit
and bundled plugin require Python 3.12; the default installation includes stock
Inference, `livepeer-gateway>=1.0,<2`, and dotenv.

Prefer `LIVEPEER_GATEWAY_TOKEN`; expand it only in memory through the official
public `livepeer_gateway.parse_token` API. An official token may yield
`signer_headers=None`, represented safely as an empty mapping. Decomposed
compatibility uses signer URL/headers plus a separate optional discovery URL
and `LIVEPEER_GATEWAY_DISCOVERY_HEADERS_JSON`. Composite and decomposed origins
must never be mixed. Without an explicit discovery URL, the official SDK may
send signer headers only to the signer-origin `/discover-orchestrators` route;
it must never send them to an independent discovery origin or application.

`doctor --provider gateway_sdk --json` reports `not_configured`,
`configured_unverified`, `discovery_ready`, `execution_ready`, or
`externally_blocked`. Unsupported Python or an unavailable SDK is prominent as
`externally_blocked` even with no configuration. Network discovery requires
`--network-discovery` and doctor never selects a runner or starts application,
reservation, payment, or model work. Validate M1 with
`python3 gates/gateway-sdk-primary/run_m1.py --json`.

Validate M2 with `python3 gates/gateway-sdk-primary/run_m2.py --json` under
Python 3.12 with official `livepeer-gateway==1.0.0`. Its real-SDK T1 fixtures
use loopback only and inert 402 material. Single-shot has no reservation or
cleanup claim. Every retained fixed-price `LiveRunnerSession` terminal path
awaits `session.aclose()` exactly once. Metered reservation fails before a call
with `sdk_reserved_metered_primitive_unavailable` because SDK 1.0 has no public
single primitive combining exact-candidate reservation, the zero
additional-challenge bound, and session-owned ongoing funding. Public
`LivePaymentSession.run_payments()` pieces may be product-composed later, but
M2 does not define that lifecycle and never uses private SDK fields. No
Decision 014 now defines the explicit native-denominated budget and leaves the
metered reserved lifecycle at the M6 boundary.

M3 adds the provider-neutral direct `text.completion` adapter and a reviewed
OpenAI-compatible application profile. It accepts one prompt of at most 256
UTF-8 bytes, `max_tokens` 1..16 (default 1), finite temperature 0..2,
`stream=false`, one operation, and at most 30 seconds. Product retries and SDK
additional payment-challenge retries are zero and fallback is false. Unknown or
incompatible applications remain non-executable. Static reviewed compatibility,
even with credentials, is `compatible_unverified`/`executable=false` until a
fresh exact read-only route observation supplies mode, price/unit, availability,
and capture time and falls within the inclusive 300-second age/30-second future
skew bounds; supplier `fresh=true` alone is insufficient. Persisted `data.raw` is canonicalized before both public
response hashes are computed, and CLI redaction preserves only shape-valid
known token counters/schema/bounds while treating every other token suffix,
credential key/passphrase, and separator/case/acronym variant as secret.
Sanitized M0 provenance and the reviewed contract ship as wheel/plugin data.
M4 registers exactly one task-named `livepeer_text_completion@v1` block and
adds its builder, portable one-block golden, discovery schemas, and validated
`run --workflow` path. The block delegates to the M3 adapter; workflow JSON
contains no provider internals. M3's former fresh-route rule is historical and
is not a Decision-020 execution prerequisite. The public
`--recorded-local --provider runner --max-cost-usd 0` mode is a shipped,
deterministic, non-paid T0/T1 harness only; it is recorded and T2-ineligible,
never a production fallback. M4's clean-shell
gate is `python3 gates/gateway-sdk-primary/run_m4.py --json`; it is offline,
T0/T1-only, blocks non-loopback egress, rebuilds source/wheel/plugin artifacts
with `PIP_NO_INDEX=1`, and runs cumulative M0-M4 regressions.

M5 is the bounded one-block text-completion canary. Decision 020 makes its
production surface `run --workflow ... --provider gateway_sdk
--max-price-wei INTEGER`: the integer is the required command-wide native
authorization budget. Official SDK discovery order, candidate iteration,
payment challenges, signer refresh, and metered ticks remain SDK-native. One
exact ledger spans every signer request and candidate; only the next tick that
would exceed the budget is rejected before signer I/O. USD actual is unknown
without authenticated PymtHouse usage. Historical doctor/identity/clearance
artifacts are not product inputs. General composition is a later ladder and M6
has not started.

Every future review prompt must include `docs/review-contract.md` verbatim.

## Phase 5 Orientation and Validation Boundary

`livepeer-workflow-kit` is the canonical product repo. Phase 2 runs
source-agnostic video through the stock installed Roboflow
`InferencePipeline`; the supervised session runtime owns audio ingest, PCM
consumption, the shared timebase, events, and artifacts. `resolve_source` is a
first-class runtime API and CLI surface, and portable workflow JSON contains
neither media-source nor audio-capture blocks.

Never edit a Roboflow fork or reference checkout. A checkout-provided import
does not count as vanilla proof. In particular,
`references/roboflow-inference` on `PYTHONPATH` is compatibility-only; clear it
for the authoritative installed-stock/full Phase 2 validation.

`meeting-memory` is a workflow pack and the live-session technical demo.
**Auto-Clipper is the Phase 4 flagship** defined by the governing roadmap.

The Phase 3 agent API is the skill plus `livepeer.cli.v1` CLI verbs:
capability discovery/search, source resolution, workflow build/validation,
session run/status/events, artifact retrieval, and bounded direct
transcription/analysis. Golden portable workflows live in
`example-workflows/`; they contain no source or audio-capture blocks.

Phase 4 bundles the separate `livepeer-auto-clipper` skill and the
`auto-clipper` pack. Its portable image workflow remains stock-Roboflow JSON.
The registered runtime recipe owns one finite-source materialization,
model-returned word timestamps, bounded Qwen ranking, local 9:16
cut/reframe/caption stages, repeated checksummed artifacts, search, and an
approval-gated publishing handoff. Use repeatable `--input KEY=JSON_VALUE` only
for scalar inputs declared by the pack.

There is no MCP server in the MVP. MCP is deferred until the roadmap's
shell-less-agent or partner-integration trigger is met. Phase 1 needs a fresh
provenance-complete meeting-memory T2 capture. The current LOC catalog exposes
no compatible image-understanding offering, so the image-first paid proof is
externally blocked and no paid vision call was attempted. A separate
one-second, one-unit Whisper smoke proves only the endpoint and settlement
path. Phase 2 still needs real-network Tier-2/Tier-3 ingest sessions plus the
live `gateway_sdk` signer-credential sub-gate. Any future vision proof must
also confirm the roadmap-required account hard spend cap. Cumulative later
gates remain red until all of those checks pass.

Use `docs/operations/remote-runner-outages.md` to diagnose an unavailable
canonical runner and prepare the bounded escalation packet before asking the
GPU-host operator to redeploy it.

Decision 010 permits the explicit `runner` provider for bounded T0/T1
development when the Livepeer data plane is unavailable. It consumes an
already-running URL from `runners.toml`; product code and gates never start the
container. Its results are non-paid and T2-ineligible and cannot satisfy any
phase gate. `endpoint` and `gateway_sdk` remain the production providers.

Decision 011 extends `runner` to the full Auto-Clipper recipe as an explicit T1
path. Transcription and ranking are recorded, synthetic providers (model-shaped
synthetic word timestamps, not model-returned; `recorded=true`). Vision is NOT
recorded: one real self-hosted call over a single locally extracted bounded frame
(`recorded=false`), accepted fail-closed only when the real usage proves one
image unit, `max_total_units=1`, no video upload, zero cost, no paid ids, valid
distinct `extracted_frame_sha256` and `model_input_sha256` (never equated; stock
decode/re-encode makes the bytes differ), and model-input dimensions equal to the
extracted frame within 512 px/1 MiB. `SessionRuntime` binds the provider-declared
`vision.screen_understanding` task from `runners.toml` for `runner`
(catalog-owned for `endpoint`/`gateway_sdk`). Per Decision 009 that one-frame
vision input is used on both `endpoint` and `runner`; the full recording is never
sent to vision. It renders real local captioned 9:16 clips (zero cost) so a
repo-less evaluator can finish Auto-Clipper without the data plane; it never
substitutes for paid T2. `gateway_sdk`/unknown are rejected with no fallback.
`doctor --provider runner` requires the real vision binding (dead vision → red)
and treats recorded transcription/ranking as advisory.

Decision 012 adds a distinct meeting-memory `runner` mode for finite sources
only. `SessionRuntime` selects `bounded_http_at_eof`, consumes the existing
single-fanout PCM tap once, waits for EOF, and invokes the canonical bounded
audio endpoint exactly once. This is genuine non-recorded local CPU ASR,
stamped self-hosted/no-payment/zero-cost/T1/T2-ineligible, with no fallback;
unsuccessful or placeholder output, absent/synthetic model identity, and
missing/non-finite explicit segment or word timing fail closed. Durable events
carry canonical shared-timebase media timing without duplicate normalization.
Video completion waits for the audio worker and bounded response before
cleanup, while cancellation reaps the bounded HTTP child and stops video,
audio, and source. Explicit `endpoint` audio requires its production API key
and cannot fall back to the runner. Live sources still require a real streaming
production provider. `--max-cost-usd 0` is accepted only for `provider=runner`
and is a usage error for production providers.

Phase 5 adds Foundation discovery as a catalog surface. The stable
`capabilities` and `search` CLI verbs prefer a configured Foundation
discovery-service response and expose an explicit LOC/local fallback when it
is unavailable; fallback does not switch the requested execution provider.

The kit also registers the portable
`livepeer_storyboard_content_generation@v1` block and
`example-workflows/storyboard-approved-recipe.json`. Storyboard execution
requires explicit workflow approval. The block never auto-confirms
Storyboard's separate cost gate: an `awaiting_confirmation` result is handed
back to the caller. The golden is source-agnostic, no external publishing is
performed, and no Roboflow checkout was edited.

`gates/phase-5/run.py` is cumulative. It validates the Foundation discovery
contract, Storyboard surface, `release/phase-5/` preparation drafts, MCP
deferral, orientation, and inherited gates. Release-prep artifacts are not
published releases; product naming and every external channel still require
human approval.

Phase 5 also requires authoritative T2 evidence from a deployed public
Foundation API and one bounded real Storyboard block execution. Templates under
`gates/phase-5/evidence/` never pass the gate. The Foundation proof covers
health, search, resolve, every declared resource hash, and dynamic freshness;
the Storyboard proof preserves execution approval, spend bounds, the
caller-owned cost-confirmation handoff, and the no-publish boundary.

Auto-Clipper's first live T2 run timed out at 900 seconds in the canonical paid
vision data plane after one materialization and one sampled frame, before any
artifact was produced. Cost and settlement remain unknown. Its historical
`.failed.json` is diagnostic only and never passes the gate; do not retry or
declare T2 green until the vision data-plane blocker is reviewed. The separate
inherited `gateway_sdk` signer-credential blocker also remains open. Phase 5
live T2 evidence is not yet present. Phase 5 found no MCP trigger, so MCP stays
deferred.
