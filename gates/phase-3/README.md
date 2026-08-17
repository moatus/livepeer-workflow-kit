# Phase 3 Gate — Skill-First Plugin

Run the cumulative, read-only gate from the canonical repository root:

```bash
python3 gates/phase-3/run.py --json
```

The gate never performs paid inference or launches an evaluator. Its two live
evidence files must be produced deliberately after loading the LOC credential:

```bash
set -a
source .env
set +a

python3 scripts/run_phase3_cli_evidence.py \
  --source /path/to/tiny-real-av.mp4 \
  --output gates/phase-3/evidence/cli-live-e2e.json
```

This T2 producer invokes the installed JSON CLI as subprocesses. It must
exercise every required verb, including a live `events --follow` observation,
and preserve runtime-owned session, event, artifact, payment, and budget
provenance without copying credential values into evidence.

Build the exact combined plugin bundle and prepare a dependency-only base
virtualenv before the T3 run:

```bash
python3 scripts/build_phase3_plugin.py --output-dir dist/phase3-plugin

python3.12 -m venv /work/livepeer-blind-base
/work/livepeer-blind-base/bin/python -m pip install '.[roboflow]'
/work/livepeer-blind-base/bin/python -m pip uninstall -y roboflow-livepeer-blocks

T3_WORK_ROOT="$(mktemp -d)"
python3 scripts/run_phase3_blind_evaluator.py \
  --work-root "$T3_WORK_ROOT" \
  --source /path/to/tiny-real-av.mp4 \
  --base-venv /work/livepeer-blind-base \
  --plugin-bundle dist/phase3-plugin/livepeer-agent-media-plugin-0.3.0.zip \
  --auth-file "$HOME/.codex/auth.json" \
  --provider runner \
  --audio-runner-url http://127.0.0.1:8080 \
  --vision-runner-url http://127.0.0.1:8081 \
  --output gates/phase-3/evidence/blind-evaluator.json
```

Use the archive path printed by `build_phase3_plugin.py` if the plugin version
changes. The evaluator receives the packaged plugin and its exact wheel, the
media fixture, and Codex authentication. The Decision 012 runner proof receives
no provider credential file or provider credential environment; it uses the
configured already-running bounded audio service with `--max-cost-usd 0`.
Bubblewrap exposes no repository checkout. `--prepare-only` is diagnostic and
cannot produce authoritative passing evidence.

The base interpreter must satisfy both the kit (Python 3.11+) and stock
`inference` (currently yielding a Python 3.11–3.12 overlap). The base is
dependency-only: uninstalling the locally built kit
removes its checkout-bearing `direct_url.json`; the harness then force-installs
the exact wheel extracted from the plugin bundle inside isolation.

The `.example.json` documents are contracts only and cannot satisfy the gate.
`phase_specific_ok` reports Phase 3 independently; `inherited_ok` preserves all
earlier failures. `ok` requires both.
