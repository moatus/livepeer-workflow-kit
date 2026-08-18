# Deferred Findings Backlog

Per Decision 015, reviewer findings below the severity gate (evidence
falsification, real spend/credential exposure, product-contract breakage) are
recorded here with the verdict that accepted them, instead of triggering new
correction/review rounds. Address as scheduled work; remove entries when
fixed, with a pointer to the fixing change.

Format: `- [milestone/verdict date] severity — finding (source review)`

## Open

- [Runtime convergence Phase 10 fixer, 2026-08-18] Medium — duplicate
  persistent-session reservation primitives remain in `runtime.py`:
  `GatewaySDKPersistentApplicationClient` is retained for structural SDK
  compatibility tests while the product audio path uses
  `_GatewaySDKUnavailableAudioTranscriptionClient`. Consolidate them in a
  later cleanup without weakening the Phase 3 no-private-SDK-mutation checks.
- [Runtime convergence Phase 10 fixer, 2026-08-18] Low — Phase 10 review
  cleanup left naming and spend-control vocabulary polish for scheduled work:
  Gateway audio/image class names still include `Unavailable` after text/audio
  became executable under detected SDK hooks, `exact_spend_ceiling` remains a
  compatibility argument on the test persistent client, throwaway `RunLimits`
  fallbacks remain in default Gateway clients constructed without run limits,
  fake signer I/O counters model stricter behavior than the real SDK exposes,
  detection-off wording still describes missing spend controls as SDK
  unavailability, and legacy native budget/spend-control terminology still
  coexists across older adapter surfaces.
- [Runtime convergence Phase 8 fixer, 2026-08-18] Informational — non-Phase8
  vocabulary remains in general CLI/help surfaces outside the rewritten skill:
  top-level help still advertises `status`, `events`, and `artifacts`; `run
  --help` still describes Gateway authorization with old budget/signer wording;
  and `resolve-source --help` still exposes diagnostic session options. The
  skill and references do not use these terms as the normal authoring path.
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
- [Runtime convergence Phase 10, 2026-08-18] Compatibility debt — Gateway SDK
  shared-runtime execution now uses upstream SDK spend controls when detected.
  Older stock 1.0 SDK installations still fail closed with
  `sdk_spend_controls_unavailable` until they expose `max_price` and
  `payment_authorizer` on the required public SDK call surfaces.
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
