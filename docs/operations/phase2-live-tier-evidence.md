# Phase 2 Three-Tier Live Evidence Runbook

This runbook captures the missing real-network Tier-2 evidence for the same
unchanged `workflow-packs/meeting-memory/workflow.json` through three separate,
durable `SessionRuntime` executions:

1. Tier 1: direct file source.
2. Tier 2: shell-free `command://ffmpeg` sidecar source.
3. Tier 3: `obs://` source with a runtime-managed MediaMTX listener and a
   bounded ffmpeg publisher.

The producer runs the tiers serially. Each session has its own session and
evidence identity, paid audio/vision usage, events, artifacts, search index,
source provenance, shared-clock proof, and cleanup record. It also derives
`audio-runtime-live.json` from the three runtime results; do not hand-edit that
file.

## Safety Preconditions

- Do not run this while the canonical vision data-plane incident is open.
  Complete `docs/operations/remote-runner-outages.md` and obtain the permitted
  GPU-host review/redeploy first.
- Confirm the LOC account hard spend cap outside this script. The producer has
  per-session work-unit and duration bounds, but it cannot configure the
  account-level cap.
- Use a fresh sessions root for every attempted live capture. Never overwrite
  or relabel a failed session.
- Use a finite A/V fixture between 4 and 8 seconds long. The producer requires
  the runtime bound to exceed fixture duration by at least six seconds, so EOF
  completes every tier before the safety budget can expire.
- Use an already installed, checksum-verified MediaMTX binary. This producer
  never downloads MediaMTX and never starts model containers.
- Clear `PYTHONPATH`. An import from a Roboflow checkout is rejected and does
  not count as vanilla evidence.

## Preflight

From `livepeer-workflow-kit/`:

```bash
env -u PYTHONPATH python3 -c \
  'import importlib.metadata as m; import inference; print(m.version("inference"), inference.__file__)'

python3 scripts/run_phase2_local_evidence.py \
  --mediamtx-binary /absolute/path/to/mediamtx \
  --evidence-dir gates/phase-2/evidence \
  --timeout 30

python3 -m pytest -q \
  tests/test_phase2_live_evidence.py \
  tests/test_phase2_gate_evidence.py
```

The installed inference version must be `1.3.5`, and its module path must not
be under this workspace's `roboflow-inference` or
`references/roboflow-inference` directories.

## Intentional Bounded Live Capture

Load endpoint credentials without printing them, then make the single explicit
live invocation:

```bash
set -a
source .env
set +a

env -u PYTHONPATH python3 scripts/run_phase2_live_evidence.py \
  --sessions-root /tmp/livepeer-phase2-live-YYYYMMDDTHHMMSSZ \
  --run-session \
  --source /absolute/path/to/meeting-av-4-to-8s.mp4 \
  --duration 15 \
  --max-fps 0.1 \
  --audio-max-total-units 11 \
  --provider endpoint \
  --runners-toml runners.toml \
  --mediamtx-binary /absolute/path/to/mediamtx \
  --output gates/phase-2/evidence/phase2-live-e2e.json \
  --audio-evidence gates/phase-2/evidence/audio-runtime-live.json
```

Those defaults bound the aggregate to three serial sessions, at most 45
requested runtime seconds, at most 33 audio work units, and 0.1 sampled video
frames per second per session. The producer writes
`phase2-live-run-manifest.json` under the sessions root before any session and
updates it after every tier.

If evidence composition fails after all three sessions completed, do not rerun
paid inference. Resume composition without credentials or `--run-session`:

```bash
env -u PYTHONPATH python3 scripts/run_phase2_live_evidence.py \
  --sessions-root /tmp/livepeer-phase2-live-YYYYMMDDTHHMMSSZ \
  --output gates/phase-2/evidence/phase2-live-e2e.json \
  --audio-evidence gates/phase-2/evidence/audio-runtime-live.json
```

If any tier execution failed, preserve that root for diagnosis and use a new
root only after the failure is resolved. A failed or partial root cannot
satisfy the producer or gate.

## Authoritative Gate

```bash
env -u PYTHONPATH python3 gates/phase-2/run.py --json
```

The gate independently requires three distinct live session IDs and evidence
IDs, validates each tier's source, workflow, paid modalities, PCM consumer,
shared clock, artifacts, search data, budget, and cleanup, and cross-checks the
derived runtime-audio document against the three tier records. Local adapter
matrix evidence alone never satisfies a live tier.
