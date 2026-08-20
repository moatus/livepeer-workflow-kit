# Livepeer Advertised Capability Access Specification

Status: Proposed — authorizing decision: Decision 024 (created in Phase 1)  
Builds on: the Runtime Convergence Specification
(`001-gateway-sdk-block-runtime-refactor.md`), whose invariants remain fully in
force  
Scope: making every capability advertised on the Livepeer network usable by
agents through the kit, without depending on network-side schema publication
or Foundation service deployment

## 1. Purpose

The live network advertises far more than the kit's typed blocks cover
(ASR, diarization, TTS, stem separation, background removal, upscaling,
image and video generation, ffmpeg transcode, and more), but discovery
feeds carry only `{app, mode, capacity, price_info, url}` — no request or
response schemas. This specification closes that gap kit-side:

1. A generic gateway call block makes every advertised single-shot app
   reachable immediately.
2. Agent-researched interface profiles give the catalog the missing
   "what calls does this app support" layer, stored as kit data in the
   format the Foundation discovery service already defines.
3. High-value apps are promoted to typed task blocks.
4. The skill teaches the full loop, including agents authoring their own
   blocks in external plugins, so a missing block is never a blocker.

## 2. Principles

- All Runtime Convergence invariants hold: stock Roboflow owns
  orchestration; blocks → drivers → transports; no task branching in
  transports; one runtime factory; `RunLimits` closed inventory; ceiling
  optional; workflow JSON holds workflow decisions only.
- The CLI catalog is the source of truth. Researched schemas are catalog
  data (`capability-manifests/`), never skill prose and never
  hand-maintained lists that can disagree with the registry.
- Honesty stamps, not freshness ceremony: every interface profile is
  `verified` (one successful live probe, with date) or `unverified`,
  displayed as such. No freshness windows, observation prerequisites, or
  re-verification gates — a stale profile fails honestly at run time.
- Generic-first, promote-when-earned: new apps are usable through the
  generic block the day they are discovered; typed blocks are an upgrade,
  not a prerequisite.
- Paid network calls are explicitly human-gated: no live probe or smoke
  test runs without the user's written spend approval and approximate
  budget for that phase.
- When the Foundation interface-profile layer deploys, kit profiles
  upstream as seed content and the local store becomes a cache. Formats
  must match the `discovery-service` contract to keep that migration
  copy-paste.

## 3. Interface Profiles

One profile per advertised app, stored under `capability-manifests/`,
merged into `capabilities`/`search`/`describe-block` output by the existing
`local_manifest` source.

Required fields (matching the discovery-service interface/offering
contract; reuse its field names exactly):

- app identifier and protocol mode (`single-shot` | `persistent`);
- API profile id when the app matches a known family (e.g.
  `openai.audio-transcriptions.multipart@1`), otherwise an app-specific
  profile id;
- request schema (JSON Schema) and content type;
- response schema and content type;
- one complete worked example call (payload and abbreviated response);
- provenance: how the schema was learned (`convention`, `source`, `probe`)
  with a source URL when one exists;
- verification: `verified: <ISO date>` after one successful live probe, or
  `unverified`.

Profiles must never contain credentials, signer material, orchestrator
addresses as required routing (addresses come from live discovery), or
testing-tier vocabulary.

When a typed/profile-backed driver uses a profile request path, the path is
validated with the same runner-relative rules as generic block input before it
can alter the discovered runner URL.

## 4. Generic Call Block

`roboflow_livepeer_blocks/livepeer_gateway_call@v1`:

- Typed inputs: `app` (string), `payload` (JSON object), optional
  `content_type`, optional `request_path`, optional `timeout_seconds`.
  `request_path` targets an app route relative to the discovered runner URL
  for JSON single-shot calls. Accepted values are empty/omitted, `/`, or a
  slash-prefixed path such as `/v1/chat/completions`; absolute URLs, query
  strings, fragments, dot segments, empty path segments, escapes, and
  backslashes are rejected before provider work.
- Outputs: `data` (parsed JSON when applicable), `content`/`content_type`
  (otherwise), `provider_metadata` (standard namespaced composition).
- Executes through the standard injected `LivepeerRuntime` via one
  passthrough driver for the published-JSON single-shot protocol family.
  The driver performs no payload interpretation beyond JSON encoding and
  safe response decoding.
- Same spend semantics as every gateway block: optional ceiling, shared
  `RunLimits`, authorizer when the SDK supports it.
- The catalog entry labels it plainly as the raw escape hatch: the caller
  owns payload correctness; profiles in the catalog tell agents the shape.
- Persistent-mode generic calls are out of scope until a concrete consumer
  exists (realtime apps stay driver-based).

## 5. Phases

Each phase is one agent workload ending in numbered acceptance criteria,
enforced by permanent tests or named structural checks landed in the same
change, one commit per phase, full offline suite green under stock and
branch SDKs. Criteria marked [LIVE] additionally require the phase's
user-approved budget and run as explicit manual operations, never as
ordinary suite tests. For promotion Phases 4 and 5, phase acceptance is
code-complete with honest gating: typed blocks, drivers, factory/catalog
bindings, profile cross-links, and offline tests complete. Per-app live
verification is rolling debt in `docs/deferred-findings.md`; the catalog
reports an app executable only after its interface profile is verified.
Until then, the block/catalog entry reports `executable: false` with the
specific reason recorded by the profile, such as discovery-unroutable,
missing `price_info`, or unverified profile. When network-side blockers
clear, verification should flip executability without code changes where
possible. Phase order: 1 and 2 may run in parallel; 3 requires 1 (and
benefits from 2); 4 and 5 require 3 and may run in parallel; 6 requires 4
and 5; 7 is last.

### Phase 1 — Generic gateway call block

Scope: the block and passthrough driver per Section 4; binding registered
through the existing factory seam; Decision 024 (one page: adopts this
specification, notes budget gating, adds no process).

Acceptance criteria:

1. The block executes through the standard runtime with zero changes to
   `LivepeerRuntime`, transports, or CLI dispatch (extensibility criterion
   re-proven on the shipped factory path).
2. Offline: fake-SDK tests cover payload passthrough, JSON and non-JSON
   responses, provider metadata composition, ceiling and no-ceiling modes,
   and driver/transport neutrality (no app-id branching anywhere in
   runtime or transport code — structural check).
3. `describe-block` shows the block with its escape-hatch description and
   typed schema.
4. [LIVE] One successful call to `livepeer-example/hello-world` and one to
   a real priced app (e.g. `rembg-bg-remove`) through
   `run --workflow ... --provider gateway_sdk`, with honest cost metadata.
5. Decision 024 exists; suite green both SDKs.

### Phase 2 — Live discovery feeds in the catalog

Scope: consume the deployed Foundation raw feed
(`/v1/discovery/raw`, `/v1/discovery/capabilities`) as the configured
`foundation` source; add the orchestrator `/discovery` document shape
(app/mode/capacity/price_info) as a source contributing price and mode;
surface advertised-but-uncovered apps.

Acceptance criteria:

1. `capabilities`/`search` merge the real feed shapes (fixture-based
   offline tests use captured copies of both feed formats; no recorded
   provider modes).
2. `search` can list advertised apps with no installed typed block and no
   interface profile — the visible gap list — clearly distinguished from
   executable entries.
3. Feed unavailability falls back exactly as today (explicit fallback
   marker, never a silent provider change; network calls only on the
   already-network commands, `validate` stays static).
4. `blocks --json` gains filtering (`--origin`, `--task`, and/or
   `--search` term) sufficient that Livepeer blocks are retrievable
   without paging 200 entries (closes the Phase 12 UX finding).
5. Suite green both SDKs.

### Phase 3 — Interface profile research sweep

Scope: one researcher per live advertised app (from the Phase 2 gap
list), producing Section 3 profiles via, in order: family convention
matching (OpenAI-compatible and other known profiles), source-repo
reading (workspace runners, name-implied public repos), and [LIVE]
budget-capped probing through the Phase 1 block. Profiles land in
`capability-manifests/`.

Acceptance criteria:

1. Every app advertised on the configured feeds at sweep time has a
   profile or an explicit `research_failed` entry stating what was tried;
   no app is silently skipped.
2. Each profile validates against a profile JSON Schema added once in this
   phase (data validation, not a gate runner), and every `verified`
   profile records its probe date and worked example from an actual
   successful [LIVE] probe within the approved budget.
3. `search`/`describe` surface profile presence and verification status;
   unverified profiles display as such.
4. The gap list from Phase 2 criterion 2 now distinguishes: typed block /
   profile only / research failed.
5. No freshness enforcement anywhere: a structural check confirms no code
   path rejects a profile by age.

### Phase 4 — Typed block promotions: audio

Scope: promote three audio apps to typed task blocks using their interface
profiles — single-shot ASR (`whisper-large-v3-asr` family), TTS
(`livepeer/parler-tts-mini`), and stem separation (`demucs-stem-split`).
Each is block + driver + binding only; task-named per protocol family;
outputs shaped for selector-friendly composition (and transcript outputs
compatible with the existing trim block's expectations).

Acceptance criteria:

1. Each block: typed manifest in the catalog, driver owning
   encode/normalize, binding through the factory seam, zero
   runtime/transport edits (structural check).
2. Offline: fake-SDK driver tests per block covering success,
   malformed-response fail-closed, and metadata composition.
3. Catalog/profile bindings report gateway executability honestly per app:
   executable only for verified profiles; otherwise `executable: false`
   with the recorded reason.
4. The catalog cross-links each typed block to the profile/app it covers;
   the generic block remains usable for the same apps (promotion never
   removes access).
5. Suite green both SDKs. [LIVE] One smoke call per block completes with
   real output and honest cost metadata only once that app is verified and
   executable; until then it remains rolling LIVE debt in
   `docs/deferred-findings.md`.

### Phase 5 — Typed block promotions: image

Scope: same pattern for image apps — background removal
(`rembg-bg-remove`), upscale (`real-esrgan-upscale`), and text-to-image
(FLUX family). This phase must solve the remote media payload question
(images/results crossing the network as bytes or URLs) in the driver
layer, and apply the same solution to the deferred
`gateway_image_payload_unsupported` debt on
`livepeer_image_screen_understanding@v1` if the mechanism fits.

Acceptance criteria:

1–3. As Phase 4 criteria 1–3, for the three image blocks.
4. Media payloads round-trip through documented driver-owned encoding
   (no local filesystem paths sent to remote apps — structural check);
   outputs land as workflow-consumable artifacts.
5. The screen-understanding gateway binding either becomes executable via
   the same mechanism or its deferred-findings entry is updated with the
   concrete remaining gap.
6. Suite green both SDKs. [LIVE] One smoke call per block completes with
   real output and honest cost metadata only once that app is verified and
   executable; until then it remains rolling LIVE debt in
   `docs/deferred-findings.md`.

### Phase 6 — Skill: the full availability loop

Scope: extend the skill with the complete flow — discover (`search`, gap
list) → typed block → generic call using a catalog profile → authoring
your own typed block in an external `WORKFLOWS_PLUGINS` package (worked
example included, using one real profile), plus when to set a ceiling.
Update provider guidance only within the existing two-sentence budget.

Acceptance criteria:

1. The skill's availability section teaches all four tiers in order with
   one worked example each; every command shown exists and its output
   matches the shipped CLI.
2. The external-plugin example is executable: following it verbatim in a
   clean environment yields a registered block visible in `blocks --json`
   (offline test replicates it).
3. No ledger/tier/milestone/decision vocabulary; no hand-maintained block
   or schema lists inside the skill (links to catalog commands instead).
4. Suite green; packaged plugin parity (skill copies identical).

### Phase 7 — Blind validation and close

Scope: Phase 12-style validation, one round: a fresh blind agent, given
only the installed surfaces, must (a) complete a task that requires an app
with a typed block, (b) complete a task that requires an app with only a
profile (generic block path), and (c) author a minimal external-plugin
block from a profile. [LIVE] under the phase budget. Experience report →
triage → fix what is product-serving → note the rest in
deferred-findings. No second blind round unless the first fails.

Acceptance criteria:

1. [LIVE] All three tasks completed by a genuinely fresh agent with
   honest cost metadata; report captured as one markdown file in docs/.
2. Triage commit traces to report items; rejected suggestions get
   one-line rationales in deferred-findings.
3. Suite green both SDKs; all phase commits recorded.

## 6. Testing Policy

- Permanent tests are offline: fake SDKs, captured feed fixtures, profile
  schema validation. They run in the ordinary suite under both stock and
  branch SDK installations.
- [LIVE] criteria are explicit manual operations gated on per-phase user
  spend approval; their outcomes are recorded in the phase's report or
  commit message, not in gates or new schemas. Promotion-phase per-app
  smoke calls apply only after the app is verified/executable; unresolved
  verification remains in `docs/deferred-findings.md`.
- No new gate runners, evidence frameworks, blind-evaluator harnesses,
  recorded provider modes, or cumulative phase machinery. The phase list
  in this document is the only tracking.

## 7. Non-Goals

- Inferring an app's wire protocol from its name.
- A universal request/response schema across apps.
- Persistent-mode generic calls without a concrete consumer.
- Freshness windows, observation prerequisites, or profile re-verification
  ceremony.
- Deploying or modifying the Foundation service (team-side; profiles are
  formatted for later upstreaming only).
- Automatic spend without the existing optional-ceiling semantics.
- An MCP server.

## 8. Completion Definition

This specification is complete when a blind agent on a clean install can:
see every currently advertised network app in the catalog with its
coverage status (typed block / profile / gap); execute any profiled
single-shot app immediately through the generic block; use typed blocks
for the promoted audio and image capabilities in composed workflows; and
follow the skill to turn any profiled app into its own typed block in an
external plugin — all without any change to the runtime, transports, or
CLI dispatch, and with every paid call remaining honestly reported and
optionally ceiling-capped.
