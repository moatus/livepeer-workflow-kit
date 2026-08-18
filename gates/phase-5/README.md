# Phase 5 Gate — Ecosystem Preparation

Run from the canonical repository root:

```bash
python3 gates/phase-5/run.py --json
```

This is a cumulative, read-only gate. It reruns Phase 4 and separately reports:

- `inherited_ok`: the cumulative Phase 4 result;
- `phase_specific_ok`: Foundation, Storyboard quarantine, release-preparation,
  deferral, evidence, orientation, and secret-scan checks;
- `cumulative_ok` and `ok`: both sets must pass.

The gate validates a hash-pinned copy of the Foundation service's
`livepeer.discovery.search.v1` golden response. It requires the strict client
to preserve API profiles, guide hashes, provenance, freshness, and both
`endpoint` and `gateway_sdk` access paths.

The Storyboard check now expects the experimental Storyboard block to remain
quarantined from default/catalog surfaces until it is bound through the current
runtime/driver path:

- `roboflow_livepeer_blocks/storyboard.py`
- block type
  `roboflow_livepeer_blocks/livepeer_storyboard_content_generation@v1`
- no shipped golden recipe
- no shipped capability manifest
- no default `load_blocks()` registration

Release drafts under `release/phase-5/` are preparation only. The gate fails if
they claim publication, select the final product name, remove approval, add an
MCP server without trigger evidence, or advertise the conditionally deferred
Faceless Channel Engine skill.

The evidence examples document their JSON contracts. Phase 5 also stays red
until both explicit live producers have written authoritative evidence:

```bash
python3 scripts/run_phase5_foundation_live_evidence.py \
  --base-url "$APPROVED_FOUNDATION_URL" \
  --expected-base-url "$APPROVED_FOUNDATION_URL" \
  --deployment-approval-reference "$DEPLOYMENT_APPROVAL_REFERENCE"
```

The Foundation producer requires the exact approved deployment twice, verifies
health/search/resolve, fetches every declared resource, and checks dynamic
freshness. It also rejects a deployment whose catalog hash differs from the
current pinned Phase 5 catalog. The producer does not run implicitly from the
gate. Placeholder or local hosts are refused by its live CLI path.
