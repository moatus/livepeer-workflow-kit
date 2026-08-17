# Phase 1 Gate

Run from `livepeer-workflow-kit`:

```bash
python3 gates/phase-1/run.py --json
```

The command always emits `livepeer.phase_gate.v1` JSON and exits non-zero when any
required check fails. Local tests, a wheel smoke install, clean repository structure,
decision records, and current orientation docs are cumulative requirements.

`evidence/loc-paid-inference.json` is a secret-free supplementary T2 endpoint proof. It
cannot satisfy the phase gate by itself. A designated real-network environment must
produce `evidence/meeting-memory-live-e2e.json` matching the checked schema and proving
both real capabilities, merged-pack runtime supervision, contract artifacts, usage, and
budget enforcement.

## Authoritative T2 runbook

This runbook makes no WebRTC/browser assumption and never starts a model container. Run
it on the designated real-deployment host with `ffmpeg`/`ffprobe` installed. The Python
interpreter supplied to the producer must have the built kit wheel and published stock
Roboflow `inference` distribution installed. A reference checkout on `PYTHONPATH` is
rejected.

1. Prepare one finite file containing both audio and video. A committed/golden A/V fixture
   may be used directly. To preserve the older still-frame + speech-WAV test media, let the
   producer materialize the file with ffmpeg by passing both `--frame` and `--audio`.

2. In the Cloudspe/LOC account, confirm the approved test wallet is funded and an account
   hard spend cap is configured. Record the confirmation time and a non-secret audit,
   ticket, or policy reference; never put a credential or payment envelope in that
   reference. The confirmation must precede the paid call.

   When a compatible image-understanding offering is present, the Phase 2 producer makes
   the single bounded endpoint call. Do not make a second Phase 1 call:

   ```bash
   set -a
   source .env
   set +a
   python3 scripts/run_phase2_provider_evidence.py \
     --paid-vision \
     --replace-existing-evidence \
     --confirmation-reference 'OPS-1234 LOC test-account cap review' \
     --confirmed-at '2026-07-27T19:59:00Z' \
     --acknowledge LOC_TEST_ACCOUNT_CAP_IS_CONFIGURED
   ```

   Evidence publication is atomic no-overwrite by default. Use
   `--replace-existing-evidence` only for an intentional reviewed regeneration of
   the canonical Phase 2 catalog/provider pair; without it, pre-existing targets
   stop the producer before catalog or paid network activity.

   Immediately import that exact provider result and its exact catalog capture. The
   importer is network-free, makes no paid request, verifies both source-file hashes,
   catalog selection, one-image/one-unit bounds, identifiers, request ordering, payment,
   settlement, and the pre-call cap confirmation, then validates the generated document
   with the Phase 1 gate contract before replacing any output:

   ```bash
   python3 scripts/import_phase1_loc_paid_evidence.py \
     --provider-evidence gates/phase-2/evidence/capability-provider-parity.json \
     --catalog-evidence gates/phase-2/evidence/loc-capability-catalog.json \
     --output gates/phase-1/evidence/loc-paid-inference.json \
     --replace-existing
   ```

   Run the import before another catalog producer refreshes
   `gates/phase-2/evidence/loc-capability-catalog.json`; an exact-file provenance mismatch
   fails closed. Omit `--replace-existing` when first writing to a review path.
   LOC currently supplies no verifiable provider-origin lifecycle receipt, so
   this command truthfully writes `external_blocked` evidence and cannot make
   the Phase 1 paid subcheck green. Do not repeat the paid request. Gate credit
   requires the external signed/independently authenticated receipt contract
   listed in Decision 013.

3. Load credentials without printing them, clear checkout import overrides, and perform
   one bounded CLI session. Use a fresh session directory. `--source` is the preferred
   path:

   ```bash
   set -a
   source .env
   set +a
   unset PYTHONPATH

   python3 scripts/run_meeting_memory_live_runner_e2e.py \
     --run-session \
     --python "$(command -v python3)" \
     --source /absolute/path/to/meeting-av.mp4 \
     --session-dir /tmp/livepeer-phase1-meeting-memory-20260720T120000Z \
     --duration 20 \
     --max-fps 0.2 \
     --audio-max-total-units 24 \
     --max-cost-usd 2.0 \
     --evidence-out gates/phase-1/evidence/meeting-memory-live-e2e.json
   ```

   For separate media inputs, replace `--source ...` with:

   ```bash
   --frame /absolute/path/to/slide.jpg \
   --audio /absolute/path/to/speech.wav \
   --source-out /tmp/livepeer-phase1-meeting-memory-source.mp4
   ```

   The producer invokes the installed stable-JSON CLI for `validate`, live `doctor`, and
   `run-session` from a temporary directory outside the repository. It saves those exact
   captures beside runtime-owned `status.json`, `events.jsonl`, artifact manifest, search
   index, and workflow result, then verifies all hashes before writing gate evidence. A
   failed run never emits passing evidence. After an interrupted producer process, the
   network-free resume/composition step is:

   ```bash
   python3 scripts/run_meeting_memory_live_runner_e2e.py \
     --session-dir /tmp/livepeer-phase1-meeting-memory-20260720T120000Z \
     --evidence-out gates/phase-1/evidence/meeting-memory-live-e2e.json
   ```

4. Run the executable gate. It rehashes the current canonical workflow and rejects stale,
   hand-authored, incomplete, checkout-imported, unexplained degradation, or
   cap-unconfirmed evidence:

   ```bash
   python3 gates/phase-1/run.py --json
   ```
