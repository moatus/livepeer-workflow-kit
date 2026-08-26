# Deferred Findings Backlog

Per Decision 015, reviewer findings below the severity gate (evidence
falsification, real spend/credential exposure, product-contract breakage) are
recorded here with the verdict that accepted them, instead of triggering new
correction/review rounds. Address as scheduled work; remove entries when
fixed, with a pointer to the fixing change.

Format: `- [context, YYYY-MM-DD] classification — finding (source review)`

## Open

- [SPEC 006 phase 6 fixer, 2026-08-23] Product-surface cleanup —
  `roboflow_livepeer_blocks/framework.py` is currently unreferenced outside
  mapped unit tests, and `roboflow_livepeer_blocks/streaming.py` mixes the
  reachable VDO audio segment source used by current block/session code with
  an apparently unreferenced standalone `LivepeerStreamingSessionRunner`
  surface. Phase 6's mapped tests pin present behavior for suite-structure
  accounting only; do not treat them as a permanent product contract. Reassess
  removal or consolidation during scheduled product-surface cleanup.
- [SPEC 006 phase 3 review, 2026-08-23] Test infrastructure follow-up —
  `tests.support.fakes.FakeGatewaySDK` covers only the no-ceiling
  promotion-driver `runner_selector`/`call_runner` surface currently shared by
  unit tests. Do not infer SDK `LiveRunnerCallResult`, `max_price`, or
  `payment_authorizer` behavior from it until a shared fake is needed by tests
  that assert capped Gateway SDK execution.
- [Advertised capability Phase 7 blind validation, 2026-08-20] Product debt —
  the verified `vllm/qwen3-coder-30b` profile remains usable through
  `livepeer_gateway_call@v1`, but the typed
  `livepeer_text_completion@v1` block fails closed on the same live response
  shape with `text_completion_response_malformed`. The generic call retained
  the response evidence: `message.content: null` with a short
  `message.reasoning` string. Phase 7 keeps the honest failure UX and does not
  reinterpret reasoning as completion text or flip catalog/profile state.
- [Advertised capability Phase 7 blind validation, 2026-08-20] Product debt —
  failed `run` envelopes can report prepayment zero cost for failures that
  occur after provider authorization and response receipt. Phase 7 observed
  this on the typed text-completion normalization failure and records that
  lane's authorized/paid spend as unknown instead of trusting the CLI's `0`
  envelope. Carry a redacted measured-cost envelope through post-response
  driver errors so future reports do not lose authorization deltas.
- [Advertised capability Phase 5 image lane, 2026-08-20] Phase 5 LIVE debt —
  `rembg-bg-remove` has a typed block, driver-owned URL/base64 media payload
  encoding, and an unverified interface profile. Sanitized read-only SDK
  discovery through the operator orchestrator override found one exact,
  eligible, single-shot route at `5970619854 wei/seconds`, with no application
  or payment operation. The first stock-workflow command failed before provider
  I/O because the deferred runtime proxy did not forward `execute_capability`;
  it was conclusively uncharged. After that interface defect was fixed and
  covered by a real stock-engine regression, the sole corrected retry reached
  the runner and failed with `provider_transport_failed` (`LivepeerHTTPError`).
  Unsigned route metadata showed a healthy app but no app-relative OpenAPI
  document. No normalized block output or artifact was produced, the profile
  remains unverified, and the catalog reason is now
  `provider_transport_failed`. The retry used a command-wide
  `60000000000 wei` authorization ceiling and an 8-second timeout. Its actual
  authorized/paid spend is unknown and charge may have occurred because the
  CLI currently loses authorization deltas on post-provider failures.
- [Advertised capability Phase 5 image lane, 2026-08-20] Phase 5 LIVE debt —
  `real-esrgan-upscale` has a typed block, driver-owned URL/base64 media
  payload encoding, and an unverified interface profile, but remains
  unverified. Foundation advertised the capability, but the captured configured
  discovery data did not provide a routable priced app endpoint for a capped
  workload probe. The catalog execution reason is `discovery_unroutable`;
  authorized and paid wei added by this diagnostic were `0`.
- [Advertised capability Phase 5 image lane, 2026-08-20] Phase 5 LIVE debt —
  `image-generation/black-forest-labs/FLUX.1-dev` has a typed text-to-image
  block and an unverified interface profile. Captured discovery includes priced
  single-shot routes at `45174031628 wei/seconds`, but the exact successful
  request/response contract remains unresolved after prior generic Gateway
  transport failure before payment. Phase 5 confirmed branch-SDK spend-control
  availability but did not send a paid workload without a concrete successful
  route contract. The catalog execution reason is `route_contract_unresolved`;
  no Phase 5 paid workload was run and added authorized/paid wei were `0`.
- [Advertised capability Phase 5 image lane, 2026-08-20] Phase 5 blocker —
  `livepeer_image_screen_understanding@v1` remains Gateway-non-executable with
  `gateway_image_payload_unsupported`. Phase 5 solved remote-safe image
  URL/base64 payloads for promoted image drivers, but the existing
  screen-understanding path still writes a bounded local workflow frame and
  invokes the older `image.analysis.http-json@v1` client without a verified
  app/profile binding for that driver. Keep the blocker visible until the
  screen-understanding driver is migrated onto the driver-owned media contract
  and a concrete advertised vision app binding is selected. A 2026-08-22 blind
  agent test independently hit this as a user-facing requirement gap: on-screen
  text extraction had to be dropped from the delivered app. Treat that as a
  second independent signal and elevate the priority.
- [Advertised capability Phase 4 audio lane, 2026-08-20] Phase 4 LIVE debt —
  `whisper-large-v3-asr` remains unverified. Token-derived configured SDK
  discovery returned `NoRunnerAvailableError`; supplemental
  `apps.pon-eth.com` route discovery exposed a priced single-shot `/app`
  candidate, but unpaid route discovery found only app health and no
  `/openapi.json` or concrete work endpoint. The final capped branch-SDK JSON
  workload used `max_price=10000000000 wei/seconds` against the supplemental
  app URL root and raised direct `LivepeerHTTPError` status 404 with body
  excerpt `404: Not Found` before any payment challenge or authorization
  callback; `authorized_wei=0`, `paid_wei=0`, `usd=0`. The catalog execution
  reason is `discovery_unroutable` until signer-origin discovery exposes a
  verified executable route. The earlier d2ab414 ASR workload still lacks a
  captured authorization counter; that run's `max_price_wei=100000000000000`
  was an SDK advertised-price ceiling, not a strict total-spend cap.
- [Advertised capability Phase 4 audio lane, 2026-08-20] Phase 4 LIVE debt —
  `demucs-stem-split` remains unverified. Token-derived configured SDK
  discovery returned `NoRunnerAvailableError`; supplemental
  `apps.pon-eth.com` route discovery exposed a priced single-shot `/app`
  candidate, but unpaid route discovery found only app health and no
  `/openapi.json` or concrete work endpoint. The final capped branch-SDK JSON
  workload used `max_price=10000000000 wei/seconds` against the supplemental
  app URL root and raised direct `LivepeerHTTPError` status 404 with body
  excerpt `404: Not Found` before any payment challenge or authorization
  callback; `authorized_wei=0`, `paid_wei=0`, `usd=0`. The catalog execution
  reason is `discovery_unroutable` until signer-origin discovery exposes a
  verified executable route. The earlier d2ab414 workload captured
  `authorized_wei=0`, `paid_wei=0` but not status code, URL, or body excerpt.
- [Advertised capability Phase 4 audio lane, 2026-08-20] Phase 4 LIVE debt —
  `livepeer/parler-tts-mini` remains unverified. Token-derived configured SDK
  discovery returned `NoRunnerAvailableError`; supplemental
  `ai-orch.transcode.ninja` route discovery exposed a single-shot `/app`
  candidate with real OpenAPI routes (`POST /v1/audio/speech` and
  `POST /v1/tts`) whose request fields do not match the shipped profile or
  typed-driver request shape. The profile records `/v1/tts` as the likely
  unverified request path, but empty `price_info` made a capped workload probe
  unenforceable (`Numeric max_price requires runner price metadata or
  payment_unit`) before authorization. The catalog execution reason is
  `missing_price_info` until price metadata makes capped verification
  enforceable.
- [Advertised capability Phase 4 audio lane, 2026-08-20] Phase 4 LIVE debt —
  cumulative advertised-capability Phase 1-4 known authorized spend is
  `85630754792 wei`; the post-review route refresh and final capped audio
  diagnostics added `0` known authorized wei. Phase 3 no-ceiling
  session-bootstrap calls are unbounded in authorization policy and unknown in
  emitted paid/total-spend metadata. The d2ab414 ASR attempt's
  `max_price_wei=100000000000000` was an SDK advertised-price ceiling, not a
  strict total-spend cap; the bounded diagnostic estimate from observed price
  times timeout is `123389250340 wei`, not an actual paid-wei record. Exact paid
  wei and USD remain unknown for successful branch-SDK calls.
- [Advertised capability Phase 4 audio lane, 2026-08-20] Follow-up —
  `runtime._provider_error` flattens `LivepeerHTTPError` into
  `provider_transport_failed` without preserving status code, URL, or body
  excerpt. Keep the current fail-closed behavior, but add a structured,
  redacted diagnostic envelope so future route/profile failures can distinguish
  HTTP status, route, and response-shape blockers without exposing credentials.
- [Advertised capability request-path amendment review, 2026-08-19] Follow-up —
  `sdk_request_path_unsupported` is covered only on the request-path execution
  path; broaden timing/coverage later without changing Phase 1 spend semantics.
- [Advertised capability request-path amendment review, 2026-08-19] Follow-up —
  reconcile Phase 1 criterion wording if it is read as requiring broad priced
  app success before SDK spend enforcement can be proven; do not paper over
  the live evidence gap.
- [Advertised capability request-path amendment review, 2026-08-19] Phase 4/5
  debt — profile-declared request paths are now usable by typed
  text-completion, but future promoted typed drivers need explicit catalog
  linkage so profile paths remain visible in their block bindings.
- [Runtime convergence Phase 12 conditional review, 2026-08-19] Record —
  Phase 12 acceptance rests on `docs/agent-experience-report-2.md` plus
  `docs/agent-experience-report-corrective.md`; report 1 is retained as the
  pre-improvement stale-installed-CLI experience that motivated fixes, not as
  final acceptance evidence.
- [Runtime convergence Phase 12 final review, 2026-08-19] Follow-up —
  `livepeer_local_media_trim@v1` now fails closed on empty or invalid
  transcript chunks before writing a clip, but its specific
  `local_media_transcript_chunks_invalid` code is normalized to
  `workflow_graph_invalid` at the agent-facing `run_workflow`/CLI envelope.
  Preserve the actionable code at the product surface and add a regression
  test for that path.
- [Runtime convergence Phase 12 conditional review, 2026-08-19] Follow-up —
  the accepted live validation workload is intentionally thin: one authored
  audio-transcribe plus local-trim workflow path, with a capped corrective
  Gateway run. Broaden independent agent coverage across text/image and more
  failure envelopes before treating Phase 12 as broad UX evidence.
- [Runtime convergence Phase 12 conditional review, 2026-08-19] Follow-up —
  the Phase 12 review noted impact-map scope drift. The misplaced Phase 12
  completion entry was removed from the Gateway SDK M0 impact map here; keep
  future runtime-convergence evidence pointers in phase reports or this
  backlog, not in M0 audit inventory.
- [Runtime convergence Phase 12 corrective run, 2026-08-19] Follow-up —
  `run` envelopes should report explicit spend-control enforcement state and a
  stable reason when paid wei or USD spend remains unknown; Phase 12 records
  the observed authorized wei and stops further live attempts instead of
  guessing spend.
- [Runtime convergence Phase 12 corrective run, 2026-08-19] Follow-up —
  `blocks --json` needs compact filtering such as origin/task/provider filters;
  Phase 12 restored exact block discovery and schema commands but leaves
  catalog ergonomics for scheduled CLI work.
- [Runtime convergence Phase 12 corrective run, 2026-08-19] Follow-up —
  shipped workflow resources should include an audio-transcribe plus local-trim
  highlight example; Phase 12 validates that agents can author the workflow
  from installed block schemas without adding another pack surface.
- [Runtime convergence Phase 12 corrective run, 2026-08-19] Follow-up —
  long `run` calls should expose progress/status events and local trim outputs
  should include checksum metadata; Phase 12 keeps runtime behavior stable and
  records the generated artifact paths and sizes.
- [Runtime convergence Phase 12 triage, 2026-08-19] Follow-up — direct
  `transcribe --provider gateway_sdk` still needs a more specific failure
  envelope and first-class `--timeout-seconds`; Phase 12 validates the workflow
  block path instead of expanding direct-helper scope.
- [Runtime convergence Phase 12 triage, 2026-08-19] Follow-up — failed
  legacy session-pack runs can name event/artifact paths that are absent after
  early validation failure; this remains session-runtime cleanup and is not
  part of the stock Roboflow workflow path.
- [Runtime convergence Phase 12 triage, 2026-08-19] Rejected — adding
  Gateway support to the legacy `auto-clipper` session pack would extend a
  superseded runtime surface; agents should use portable workflow JSON and
  installed blocks.
- [Runtime convergence Phase 11 final review, 2026-08-19] Medium —
  capped-mode Gateway accounting authorizes `attempt.max_price_wei` for every
  payment tick, and the branch SDK currently echoes the requested ceiling into
  that field rather than the exact amount paid. This preserves Phase 10's
  fail-closed semantics and does not affect Phase 11's unlimited default, but
  it makes capped multi-tick runs exhaust after repeated ceiling-sized
  authorizations rather than observed spend.
- [Runtime convergence Phase 11 final review, 2026-08-19] Low — the suite
  has no stock-shaped execution test for the Gateway audio/session path with
  no ceiling. Manual review verified `reserve_session` reaches the SDK without
  unsupported spend-control kwargs, but only catalog executability and text
  execution are regression-tested.
- [Runtime convergence Phase 11 final review, 2026-08-19] Low — branch
  no-ceiling tests read fake default values for `max_price`, so they cannot
  distinguish omitting the kwarg from explicitly passing `max_price=None`.
  Sentinel probing verified the runtime omits it; strengthen the assertion in
  scheduled test cleanup.
- [Runtime convergence Phase 11 background review, 2026-08-22] Low — the
  full-suite stock-vs-branch runs prove import compatibility but do not bind
  Gateway tests to the installed SDK package. Gateway tests inject fakes or
  monkeypatch `load_gateway_sdk`; add a narrow installed-SDK detection test so
  the dual run differentiates stock `available=False` from branch
  `available=True`.
- [Runtime convergence Phase 10 fixer, 2026-08-18] Medium — duplicate
  persistent-session reservation primitives remain in `runtime.py`:
  `GatewaySDKPersistentApplicationClient` is retained for structural SDK
  compatibility tests while the product audio path uses
  `_GatewaySDKUnavailableAudioTranscriptionClient`. Consolidate them in a
  later cleanup without weakening the Phase 3 no-private-SDK-mutation checks.
- [Runtime convergence Phase 10 fixer, 2026-08-18] Low — Phase 10 review
  cleanup left naming and spend-control vocabulary polish for scheduled work:
  Gateway audio/image class names still include `Unavailable` after text/audio
  became executable, `exact_spend_ceiling` remains a
  compatibility argument on the test persistent client, throwaway `RunLimits`
  fallbacks remain in default Gateway clients constructed without run limits,
  fake signer I/O counters model stricter behavior than the real SDK exposes,
  and legacy native budget/spend-control terminology still coexists across
  older adapter surfaces.
- [Runtime convergence Phase 8 fixer, 2026-08-18] Informational — non-Phase8
  vocabulary remains in general CLI/help surfaces outside the rewritten skill:
  top-level help still advertises `status`, `events`, and `artifacts`; `run
  --help` still describes Gateway authorization with old budget/signer wording;
  and `resolve-source --help` still exposes diagnostic session options. The
  skill and references do not use these terms as the normal authoring path.
- [Runtime convergence Phase 8 background review, 2026-08-25] Informational —
  the Opus review of the skill rewrite applies only to commit
  `1bdd5ca0f5f6d3e7046946d2459f02629ba8840a`, which is no longer an ancestor
  of the current branch. Current HEAD has moved past Phase 8, uses
  `docs/specifications/001-gateway-sdk-block-runtime-refactor.md`, and the
  skill now follows scalar `error`, top-level `error_code`, and
  `suggested_fix` fields rather than the stale `error.actions` shape noted in
  that point-in-time review.
- [Runtime convergence Phase 8 background review, 2026-08-25] Informational —
  the separate Opus final-acceptance review that returned **not acceptable**
  was verified against clean commit
  `56f6fe8` only. The current branch has advanced beyond that point, so its
  findings and verdict must not be extrapolated to HEAD without a fresh
  current-tree review.
- [Runtime convergence Phase 9 background review, 2026-08-25] Informational —
  the Phase 9 acceptance report for
  `a4c72155e5d6c9b819a02aeeb1f2750d76e1ec7c` described the then-current
  Gateway contract as requiring positive `max_price_wei`. Decision 023 later
  amended that policy: `--max-price-wei` is now optional, with absence meaning
  unlimited Gateway SDK execution. Treat that clause as historical; the Phase
  9 verdict remains valid under the rules that applied to its commit.
- [Runtime convergence Phase 4 re-review, 2026-08-18] Phase 5/6 debt —
  runtime provider clients still contain temporary application/route bindings
  (`endpoint` OpenAI chat defaults, endpoint audio defaults, and the
  `gateway_sdk` text canary offering lookup). Phase 4 leaves those decisions
  in place only to avoid a route-binding refactor while fixing endpoint parity;
  this entry is recorded Phase 5/6 debt, not a structural tracker. Phase 6
  removed the direct CLI and image-block provider constructors but still leaves
  these defaults centralized in the one runtime factory. Move them into
  installed driver/application binding declarations when that binding surface
  is split from construction.
- [Runtime convergence Phase 4 re-review, 2026-08-18] Phase 5/6 debt —
  endpoint transports now pass the runtime deadline as bounded request
  timeouts to open, broker, and settle calls, but the LOC clients are
  synchronous and run inside worker threads. `asyncio.wait_for` can time out
  the awaiting runtime path, but Python cannot forcibly kill the in-flight
  sync HTTP thread; replace or wrap these clients with cancellable async
  transports when endpoint construction is consolidated.
- [Runtime convergence Phase 4 re-review, 2026-08-18] Low — the
  `_nested_safe_product_error` exception-chain scan changed from depth-8
  traversal to node-budget traversal, but still relies on a fixed node budget.
  No current Phase 4 path expands exception graphs; revisit during
  finite-workflow cleanup.
- [Runtime convergence Phase 4 re-review, 2026-08-18] Low — audio
  transcription metadata still names the realtime WebSocket protocol even when
  the endpoint client adapts an HTTP LOC call into the driver contract. This is
  a driver-contract marker, not proof of HTTP/WebSocket transport identity;
  split protocol and transport metadata during driver binding cleanup.
- [Runtime convergence Phase 3b, 2026-08-17] Phase 4/7 debt —
  `livepeer_roboflow/capabilities/adapters.py` still contains the legacy
  `_gateway_application_payload` text-completion domain coupling. It is now
  explicit and structurally tested against token-evasion, but should be removed
  when adapter-local provider construction is deleted.
- [Runtime convergence Phase 3b, 2026-08-17] Phase 5 debt — Livepeer-block
  detection still relies on discriminator prefixes; alias/catalog
  reconciliation should move to the installed block catalog discriminator
  convention work.
- [Decision 020 product-frame audit, 2026-08-17] Advisory — packaged catalog entries
  still carry historical observation/freshness metadata. Decision 020 does not
  consume it as an execution gate; remove or rename the stale metadata during
  the next catalog parity cleanup without reintroducing runtime prerequisites.
- [M2 closure, 2026-08-16] Low — `_redact_string` replaces secret values by
  naive substring match with no minimum-length guard; degenerate
  one-character values corrupt enum strings. Hardening note only; realistic
  credential lengths are unaffected.
- [M2 closure, 2026-08-16] Low — the authoritative provider-metadata boundary
  is scoped to `gateway_sdk`; a hostile `endpoint` response can still set
  `provider_metadata.payment_observed` and arbitrary `status`. Intended
  legacy trust model; carry into Phase 2 / M6 provider-parity work.
- [M3 closure, 2026-08-16] Low — a field literally named `key` stays readable
  because the `*key` redaction rule requires a credential stem (deliberate,
  keeps `monkey`/`keyboard`/`primary_key_count` intact). Revisit only if a
  real surface emits bare `key` credentials.
- [M3 closure, 2026-08-16] Low — `run_m3.py` deselects the fresh-wheel rebuild
  test, so package parity is byte-comparison against checked-in `dist/`
  artifacts rather than an independent rebuild; external-activity fields are
  asserted constants. Revisit when a package index is available in the gate
  environment.
- [M4 closure, 2026-08-16] Follow-up — the Phase 4 blind-evaluator bundle
  predates the M4 authoring surface and needs a refresh under its own phase
  gate (explicitly not papered over by M4).
- [M4 closure, 2026-08-16] Pre-existing — Roboflow `sys.path` ordering
  pollution makes `test_storyboard_block` and `test_workflows_plugin_loading`
  fail under full-suite ordering while passing in isolation; two packaging
  tests require `setuptools.build_meta`/package-index access unavailable in
  gate environments.
- [Workspace, 2026-08-16] Pre-existing — the kit's `.gitignore` is deleted in
  the dirty tree; `.env` stays untracked only via `.git/info/exclude`.
  Restore `.gitignore` when the dirty tree is next reconciled.

## Resolved

- [Advertised capability vLLM verification, 2026-08-20] Fixed —
  capped branch-SDK execution verified the raw `vllm/qwen3-coder-30b`
  interface profile after the schema and worked example were aligned to the
  observed OpenAI chat-completion envelope. The confirming CLI probe used
  branch-SDK code from `feat/caller-spend-ceilings` at `859eeed`,
  `request_path: /v1/chat/completions`, OpenAI request model
  `qwen3-coder-30b`, `max_tokens=2`,
  `max_price_wei=100000000000000`, and completed with
  `authorized_wei=42455773258`, `paid_wei=unknown`, and `usd=unknown`.
  Response details: provider status `completed`, response model
  `qwen3.8-27b`, `finish_reason=length`, `message.role=assistant`,
  `message.content=null`, `message.reasoning="The user"`, and usage
  `prompt_tokens=44`, `completion_tokens=2`, `total_tokens=46`. This resolves
  the earlier Phase 1 priced single-shot/request-path/vLLM model-binding
  deferred evidence for the raw interface profile; it does not fabricate paid
  wei or USD and does not claim non-null typed text-completion output. The
  workflow/input/response SHA-256 values in the profile identify unretained
  non-secret artifacts; the raw workflow and response artifacts are not
  committed.

- [Runtime convergence Phase 11, 2026-08-19] Fixed Phase 10 compatibility debt:
  stock `livepeer-gateway` 1.0 Gateway text/audio execution no longer depends
  on spend-control hooks when no ceiling is requested; requested ceilings still
  fail closed with `sdk_spend_controls_unavailable` if the installed SDK cannot
  enforce them.

- [Runtime convergence Phase 7 deletion sweep, 2026-08-18, commit
  `0d896d8`] Fixed —
  default `load_blocks()` registers only task/capability blocks. Legacy
  source, capture, and session wrappers are no longer part of the default
  plugin surface, which removes their reachable provider constructors from the
  shipped block registry.
- [Runtime convergence Phase 7 deletion sweep, 2026-08-18, commit
  `0d896d8`] Fixed —
  runtime image execution rejects non-empty legacy `session_id`, `model_id`,
  `vision_backend`, and `florence2_runner_url` fields before provider work.
- [Runtime convergence Phase 7 deletion sweep, 2026-08-18, commit
  `0d896d8`] Fixed —
  image block `image_understanding` defaults now use the same `("<CAPTION>",)`
  task set as the direct `analyze` runtime driver.
- [Runtime convergence Phase 7 deletion sweep, 2026-08-18, commit
  `0d896d8`] Fixed —
  public provider surfaces no longer export or advertise `runner`; CLI help,
  skill guidance, pack docs, and default capability output are limited to
  production providers.
- [Runtime convergence Phase 7 deletion sweep, 2026-08-18, commit
  `0d896d8`] Fixed —
  public CLI/block result scans assert that `testing_tier`, `t2_eligible`,
  `phase`, `gate`, and `evidence` fields are not emitted by the current
  product surfaces.
- [Runtime convergence Phase 7 deletion sweep, 2026-08-18, commit
  `0d896d8`] Fixed —
  direct `transcribe`/`analyze` no longer accept discovery-only flags. The
  shared runtime-backed helper path remains the only execution path for those
  verbs.
- [Runtime convergence Phase 7 deletion sweep, 2026-08-18, commit
  `0d896d8`] Fixed —
  `EndpointImageAnalysisApplicationClient.analyze_image` now passes the
  bounded runtime `timeout_seconds` into the endpoint image-understanding
  client. The remaining synchronous worker-thread cancellation limitation is
  still tracked separately as endpoint transport debt.
- [Decisions 015–016 adoption, 2026-08-16] Process — Decision 016 legitimately
  refreshes the gateway SDK integration contract, which now carries both
  decisions' implementation discipline. It is not the end-of-ladder
  orientation binding refresh: keep the kit `CLAUDE.md`/`AGENTS.md` byte-stable
  through the suspended M5 proof, then fold Decisions 015–016 into them when
  final ladder artifacts are bound. Until then the workspace orientation and
  `decisions/015-*`/`decisions/016-*` are authoritative.
- [M5 diagnostic / DISCOVERY_RETRY_SAFE, 2026-08-16] Low —
  `rejected_reason_counts` validates safe identifier syntax rather than a
  finite failure-code allowlist. The document remains secret-safe and cannot
  trigger execution or spend; consider a versioned allowlist during scheduled
  diagnostic-schema maintenance, not this Decision 016 implementation pass.
- [Blind authoring acceptance, 2026-08-16] Instrumentation advisory — the
  socket-construction counter can observe local socket object construction even
  when egress and DNS remain denied and no connection is attempted. Keep
  construction, DNS, connect, and transmitted-network counters distinct in a
  future blind harness revision; this does not change the product's offline
  no-egress contract.
