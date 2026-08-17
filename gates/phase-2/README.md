# Phase 2 Gate

Run from `livepeer-workflow-kit`:

```bash
python3 gates/phase-2/run.py --json
```

The command emits exactly one `livepeer.phase_gate.v1` JSON document. It
reruns and parses Phase 1, then validates Phase 2 against current source and
seven secret-free evidence documents. Missing, malformed, stale, or externally
blocked evidence exits non-zero. The gate never downloads MediaMTX and never
makes a paid call.

## Required evidence

Evidence producers write these files under `gates/phase-2/evidence/`:

| File | Required proof |
| --- | --- |
| `workflow-runtime-parity.json` | The current canonical workflow's exact SHA-256 ran unmodified through an installed stock `InferencePipeline` outside a checkout and through the supervised session runtime. |
| `ingest-local-contract.json` | Built-in adapter matrix, owned lifecycle, one-upstream AV fanout, known-marker drift, and adversarial YAML behavior. |
| `mediamtx-rtmp-e2e.json` | An actual local MediaMTX process, ffmpeg RTMP publisher, product adapter, control API observation, both AV branches, and cleanup. |
| `capability-provider-parity.json` | Normalized endpoint/`gateway_sdk` parity. Decision 003 permits recording the missing-signer blocker, but the separate live sub-gate remains failed until a bounded real reserve/pay/execute/cleanup call succeeds. |
| `loc-capability-catalog.json` | A real `/v1/capabilities` response merged dynamically with `runners.toml`, retaining every offering and provenance. |
| `phase2-live-e2e.json` | Agent-drivable T2 proof from three distinct runtime sessions using the same workflow: Tier-1 file, Tier-2 command sidecar, and Tier-3 `obs://` with managed MediaMTX. Each tier carries source, session/evidence, payment, artifact, shared-clock, and cleanup provenance. |
| `audio-runtime-live.json` | Producer-derived runtime PCM/usage/payment evidence cross-bound to all three live tier session and evidence identities. It is never a hand-authored substitute. |

The checked semantic contract is intentionally stricter than a JSON shape.
Examples in `evidence/*.example.json` illustrate evidence categories but cannot
satisfy the gate; the live tier/audio documents are emitted by the producer.

Set `MEDIAMTX_BINARY` to an already installed or separately verified binary
when running the local evidence producer. The gate must not fetch binaries or
silently substitute a mocked server.

Use the exact bounded producer sequence in
[`docs/operations/phase2-live-tier-evidence.md`](../../docs/operations/phase2-live-tier-evidence.md).
The resume path performs no inference; only the runbook's explicit
`--run-session` invocation starts the three real-network sessions.

## Reuse the paid endpoint proof for Phase 1

After an operator confirms the Cloudspe/LOC test-account hard spend cap, a successful
`--paid-vision` run records the one genuine bounded endpoint call and the catalog used to
select it. Import it into the Phase 1 supplementary contract without another network or
paid request:

```bash
python3 scripts/import_phase1_loc_paid_evidence.py \
  --replace-existing
```

The confirmation time must precede the endpoint call. Run the importer before any later
catalog refresh: it binds the endpoint result to the exact Phase 2 catalog evidence file
and fails closed if either source, selection, image bound, job/work identity, request
order, payment/settlement result, hash, or confirmation is inconsistent.
Because LOC currently returns no normative signed or independently verifiable
lifecycle receipt, the importer emits `external_blocked`; local JSON cannot
satisfy the paid subcheck. Decision 013 documents the required external receipt
bytes, signature, signer binding, and replay-resistant lifecycle fields.

## Credentialed gateway parity continuation

The endpoint proof is already recorded. After the clearinghouse provisions
`LIVEPEER_GATEWAY_SIGNER_URL` and
`LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON`, run exactly one new, one-unit
`gateway_sdk` proof with the gateway extras installed:

```bash
python3 -m pip install -e '.[gateway]'
set -a
source .env
set +a
python3 scripts/run_phase2_provider_evidence.py \
  --live-gateway \
  --replace-existing-evidence \
  --confirmation-reference 'OPS-1234 LOC test-account cap review' \
  --confirmed-at '2026-07-27T19:59:00Z' \
  --acknowledge LOC_TEST_ACCOUNT_CAP_IS_CONFIGURED
python3 gates/phase-2/run.py --json
```

`--live-gateway` performs no LOC catalog request. Before any gateway network
activity it opens and hashes the exact existing
`loc-capability-catalog.json` inode, verifies that its ID, file SHA, response
SHA, observation time, selected capability/offering, and full Phase 2
structure match the prior paid endpoint proof, and rejects a future or
more-than-one-hour-old catalog capture. If that exact continuation material is
unavailable, stale, symlinked, wrapper-swapped, or otherwise inconsistent, the
command fails closed before gateway activity. A fresh catalog wrapper cannot
be substituted because that would sever the endpoint proof's file-hash
binding.

The explicit `--replace-existing-evidence` policy is required here because the
successful preflight continues and atomically replaces the provider document
while leaving its exact catalog file untouched. The producer always writes
`capability-provider-parity.json`, including a secret-free failed lifecycle
record when reservation, execution, payment observation, or cleanup fails.
Missing signer inputs remain the explicit Decision 003 external blocker.

`evidence/loc-paid-transcription-smoke.json` separately records the successful
one-second, one-unit Whisper endpoint and settlement smoke. It is executable,
secret-free supplementary evidence only: it does not satisfy vision,
meeting-memory, ingest-tier, `gateway_sdk`, or account hard-spend-cap checks.

Phase 2 also requires Decisions 003 and 004 with matching roadmap/spec
amendments, no active source block in the canonical graph, clean artifact
hygiene, and Phase 2 state in all four workspace/kit orientation documents.
