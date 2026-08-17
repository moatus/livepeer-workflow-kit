# Phase 5 Gate — Ecosystem Preparation

Run from the canonical repository root:

```bash
python3 gates/phase-5/run.py --json
```

This is a cumulative, read-only gate. It reruns Phase 4 and separately reports:

- `inherited_ok`: the cumulative Phase 4 result;
- `phase_specific_ok`: Foundation, Storyboard, release-preparation, deferral,
  evidence, orientation, and secret-scan checks;
- `cumulative_ok` and `ok`: both sets must pass.

The gate validates a hash-pinned copy of the Foundation service's
`livepeer.discovery.search.v1` golden response. It requires the strict client
to preserve API profiles, guide hashes, provenance, freshness, and both
`endpoint` and `gateway_sdk` access paths.

The Storyboard check expects:

- `roboflow_livepeer_blocks/storyboard.py`
- block type
  `roboflow_livepeer_blocks/livepeer_storyboard_content_generation@v1`
- `example-workflows/storyboard-approved-recipe.json`
- golden pattern `storyboard-approved-recipe`
- `capability-manifests/storyboard-content-generation.json`

Storyboard must require explicit execution approval, never auto-confirm its
cost gate, and never publish.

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

python3 scripts/run_phase5_storyboard_live_evidence.py \
  --wheel /path/to/roboflow_livepeer_blocks-*.whl \
  --recipe /path/to/approved-recipe.json \
  --base-url "$APPROVED_STORYBOARD_URL" \
  --expected-base-url "$APPROVED_STORYBOARD_URL" \
  --execution-approved \
  --execution-approval-reference "$EXECUTION_APPROVAL_REFERENCE" \
  --account-spend-cap-confirmed \
  --account-spend-cap-reference "$ACCOUNT_SPEND_CAP_REFERENCE" \
  --approved-spend-limit-usd 0.05
```

The Foundation producer requires the exact approved deployment twice, verifies
health/search/resolve, fetches every declared resource, and checks dynamic
freshness. It also rejects a deployment whose catalog hash differs from the
current pinned Phase 5 catalog. The Storyboard producer installs the supplied
wheel in isolation, runs one bounded approved recipe, records a non-secret
account-cap reference, and never confirms the separate cost gate or publishes.
For a terminal job, also pass `--cost-confirmation-reference` and
`--post-execution-account-reference`; an awaiting-confirmation handoff has not
crossed that cost gate. Neither producer runs implicitly from the gate.
Placeholder or local hosts are refused by their live CLI paths.
