# Decision 007 — Require Phase 5 Real-Network Ecosystem Proof

## Context

The roadmap's testing table requires T2 at every phase gate, while the
following timing paragraph names concrete T2 scenarios only for Phases 1
through 4. Phase 5 introduces two externally operated surfaces: the
Foundation Discovery API and approved Storyboard execution. Treating local
fixtures, embedded catalog data, or a Storyboard dry run as Phase 5 completion
would contradict the cumulative testing rule and would not prove that an
installed agent can use either surface.

External publication and deployment approval, service credentials, and
Storyboard cost confirmation remain human touchpoints. Those boundaries must
stay visible as red executable sub-gates rather than being silently skipped.

## Options

1. Interpret the Phase 1–4 timing list as exempting Phase 5 from T2.
2. Reuse inherited Phase 4 T2 as the only real-network proof in Phase 5.
3. Apply the "every phase gate" rule to the new Phase 5 surfaces and define
   bounded, secret-free evidence contracts for each.

## Choice

Choose option 3.

- Foundation evidence must come from a deployed service and cover health,
  search, resolve, every declared per-profile resource and content hash, plus
  access-path-specific availability freshness.
- Storyboard evidence must exercise the packaged block against the real
  service under explicit execution approval and a bounded request. It must
  preserve the service's cost-confirmation boundary and prove that no external
  publishing occurred.
- Local fixtures, dry runs, examples, and inherited T2 remain valuable T0/T1
  or regression evidence, but cannot satisfy these Phase 5 sub-gates.
- Missing deployment approval, credentials, or cost confirmation is reported
  explicitly; no evidence is fabricated and no external action is taken
  without the corresponding human approval.

## Consequences and verification

- `gates/phase-5/` remains phase-specific red until both authoritative evidence
  files pass their JSON-assertable validators.
- Release drafts may be prepared while the live sub-gates remain open, but
  Phase 5 is not called complete.
- The MCP-server trigger, external publishing boundary, and product-name
  approval remain unchanged.

## Governing text amended

- `../proposal/livepeer-agent-media-roadmap.md`, Phase 5 exit criteria and T2
  timing.
- `../proposal/livepeer-agent-media-product-spec.md`, post-MVP discovery and
  Storyboard verification boundary.
