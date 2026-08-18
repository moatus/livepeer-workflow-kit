# Deferred Findings Backlog

Per Decision 015, reviewer findings below the severity gate (evidence
falsification, real spend/credential exposure, product-contract breakage) are
recorded here with the verdict that accepted them, instead of triggering new
correction/review rounds. Address as scheduled work; remove entries when
fixed, with a pointer to the fixing change.

Format: `- [milestone/verdict date] severity — finding (source review)`

## Open

- [Runtime convergence Phase 3b, 2026-08-17] Phase 4/6 debt — the
  consolidated `gateway_sdk` text-completion runtime path intentionally fails
  closed with `sdk_spend_ceiling_unavailable` until the official SDK exposes an
  exact safe spend primitive for single-shot application calls. Do not record
  this as Gateway SDK execution success.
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
