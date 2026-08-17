# Phase 4 Gate — Auto-Clipper

This cumulative gate validates the Phase 4 flagship: a packaged agent turns a
finite HTTP(S) recording into ranked, captioned 9:16 clips and a local,
approval-gated publishing handoff.

Run from the repository root:

```bash
python3 gates/phase-4/run.py --json
```

The gate consumes evidence and never performs paid inference or external
publishing. Evidence producers must write:

- `evidence/auto-clipper-live-e2e.json`: T2 real-network full loop.
- `evidence/blind-evaluator.json`: T3 evaluator with only the packaged plugin
  and source URL in an environment where neither a repository checkout nor
  production credentials exist. Its execution lane is self-hosted runner/T1,
  with no payment activity, and is explicitly T2-ineligible.

The corresponding `.example.json` files are complete contract examples, but
contain `"example": true` and cannot satisfy the live gate.

Produce T2 deliberately after loading the LOC credential:

```bash
set -a
source .env
set +a

python3 scripts/run_phase4_auto_clipper_evidence.py \
  --output gates/phase-4/evidence/auto-clipper-live-e2e.json \
  --timeout 900
```

The producer creates and serves its bounded finite fixture, performs the paid
vision, transcription, and Qwen stages, and writes durable failed evidence if
the run cannot complete. The historical 2026-07-20 attempt timed out after 900
seconds while the portable vision workflow awaited a broker result, after one
source materialization and one sampled frame and before any artifacts were
produced. Charge and settlement remain unknown. The immutable failure record
does not identify the serving model or offering, so it must not be attributed
to any particular model. Do not retry paid vision until the remote vision
data-plane path has been operationally reviewed.

After a successful T2, rebuild the combined bundle so its manifest binds the
current Auto-Clipper skill, pack, and wheel. Then run the evaluator in a new
empty directory outside every checkout:

```bash
python3 scripts/build_phase3_plugin.py --output-dir dist/phase3-plugin

python3 -m venv /tmp/livepeer-blind-base
/tmp/livepeer-blind-base/bin/python -m pip install 'inference>=1.3,<2'

T3_WORK_ROOT="$(mktemp -d)"
python3 scripts/run_phase4_blind_evaluator.py \
  --work-root "$T3_WORK_ROOT" \
  --source /path/to/real-recording.mp4 \
  --base-venv /tmp/livepeer-blind-base \
  --plugin-bundle dist/phase3-plugin/livepeer-agent-media-plugin-0.3.0.zip \
  --provider runner \
  --vision-runner-url http://127.0.0.1:8081 \
  --auth-file "$HOME/.codex/auth.json" \
  --output gates/phase-4/evidence/blind-evaluator.json
```

Use the archive path printed by `build_phase3_plugin.py` if the plugin version
changes. `--prepare-only` proves setup only and cannot satisfy T3.

Runner is the default and only execution identity accepted by the T3 gate.
The producer does not copy `.env` into that namespace and records
`production_credentials_present: false`. Evidence must declare
`satisfies_t3: true`, `satisfies_t2: false`, and
`phase_gate_role: t3_only`. Decision 011 now supports the full runner recipe:
one real self-hosted vision call over a bounded extracted frame plus recorded
synthetic transcription and ranking, with no payment activity. Session
`sess_01KYKFXRVZS9QGS36C777244P5` completed that product path with seven
verified artifacts, a 1080x1920 captioned clip, and no publishing. The
evaluator must still retrieve and validate those outputs through the product
artifact surface; the product session is not itself blind-evaluator evidence.
An unavailable runner or missing/invalid proof remains a fail-closed
diagnostic with zero gate credit. Never use runner evidence to relabel or
replace the separate paid T2 requirement.

`phase_specific_ok` reports the Phase 4 checks independently.
`inherited_ok` reports the cumulative Phase 3 result. `ok` and
`cumulative_ok` require both. The known signer-credential sub-gate therefore
remains red until credentials are provisioned; it is never ignored or
relabelled even when every Phase 4-specific check is green.

The T2 evidence must prove:

- one runtime materialization of a finite HTTP(S) source, with a positive
  authoritative transport request count (HTTP clients may probe or range-fetch);
- real paid endpoint STT with model-supplied word timestamps;
- real paid Qwen ranking with bounded usage and payment metadata;
- enforced stage artifact, byte, and cost caps;
- ordered runtime lifecycle events;
- verified required artifacts, including a packaged-schema-valid
  `execution_proof` correlated to its artifact-manifest ID and checksum, plus
  at least one ffprobe-confirmed 9:16 MP4, burned captions, and caption sidecar;
- clip/source bounds and selection limits;
- a prepared handoff requiring approval with no external upload; and
- source, workspace, and process cleanup.

The T3 evidence must prove environmental and credential isolation, success
from the packaged skill and CLI alone, bundle/wheel/manifest hash
reconciliation, a producer-observed read of the packaged
`livepeer-auto-clipper/SKILL.md`, and producer-observed product CLI plus
status/artifact correlation. Product `--help` is optional. Exactly one of all
seven output classes is required: `execution_proof`, `transcript_words`,
`ranked_moments`, `clips_manifest`, `publish_manifest`, `vertical_clip`
(session `captioned_clip`), and `caption_sidecar` (session `clip_captions`).
The evaluator verifies list/get checksums for all seven, versioned transcript
and ranking JSON identities against `execution_proof`, the 9:16 captioned clip,
and cleanup. The gate independently requires the paid T2 evidence file; no
runner result can satisfy it.
