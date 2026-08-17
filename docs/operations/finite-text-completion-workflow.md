# Finite Text-Completion Workflow

Milestone M5 exposes the bounded `text.completion` canary as exactly one portable
Roboflow block: `livepeer_text_completion@v1`. The block owns no provider
transport. It delegates to the injected `TextCompletionCapabilityAdapter`, so
SDK discovery, signer, payment, reservation, settlement, and session objects
never appear in workflow JSON.

Run the README's marked Decision 020 clean-install sequence verbatim. It
installs the default wheel, materializes `workflow.json`, validates it through
the installed-stock engine, and completes the recorded-local check. That is the
only current install/build/validate/recorded-local example.

The search result includes the block type, exact required input/output schemas,
the single-shot bound, and the expected price unit. The production command owns
fresh in-memory discovery; no route artifact is an execution input.

A genuinely executable, clean-installed T0/T1 run is the recorded command in
that same marked sequence.

Every `--input` value is JSON and its key must be declared by the workflow.
The CLI requires an explicit provider and provider-appropriate cost field, rejects graph/provider
mismatches, validates with the installed stock Roboflow parser before provider
construction, and never falls back. Before importing stock Roboflow, the CLI
self-configures the installed `roboflow_livepeer_blocks` workflow-only plugin
runtime and disables stock release-version checks before importing the CLI or
stock engine. This applies to both `livepeer-roboflow` and
`python -m livepeer_roboflow`; operators do not need to export
`WORKFLOWS_PLUGIN_ONLY_CORE` or `WORKFLOWS_PLUGINS`.
`--recorded-local` is an explicit
deterministic shipped binding. It is `recorded=true`, T1, non-paid, and
T2-ineligible; it never earns production credit. Without that flag, `runner`
requires an explicit real self-hosted binding. The production `gateway_sdk`
path is the M5 bounded one-block canary, not a general arbitrary Roboflow
executor:

```bash
python3.12 -m livepeer_roboflow run --workflow workflow.json \
  --input prompt='"Reply with OK."' \
  --input provider='"gateway_sdk"' \
  --provider gateway_sdk --max-price-wei 1000000000000000 \
  --timeout-seconds 5 --json
```

`--max-price-wei` is the required command-wide native authorization budget.
The signer receives the exact integer padded per-unit SDK rate. Each signer
request is one ledger tick, and the next tick is rejected before signer I/O if
it would exceed the remaining command budget. The timeout covers discovery and
all SDK candidate calls. SDK cursor order, payment challenges, signer refresh,
and metered ticks otherwise retain SDK behavior.

A successful run keeps completion text in CLI JSON and persists `workflow.json`, `workflow-result.json`,
`events.jsonl`, `status.json`, `run-metadata.json`, and
`artifacts/manifest.json`, plus the established search index. Metadata binds
deterministic workflow, per-input, combined-input, result hashes, and the cost
object. Native authorized/paid values are explicit known-or-unknown states; USD
actual is unknown unless an authenticated PymtHouse usage result supplies the
value plus source/status. Input
values, credentials, raw SDK/payment/session identities, and provider-control
claims are not persisted.

On failure, the finite `--json` path still writes exactly one
`livepeer.cli.v1` object to stdout. Stock Inference logging is isolated from
that stream. Only a validated product `FiniteWorkflowError` found in the
bounded cause/context chain may restore structured gateway failure and
ledger/cost evidence; every other nested exception becomes a generic failure
without third-party text or attributes. Unobserved counts and payment values
remain explicit `unknown`, never inferred as zero.

Run the offline clean-shell M4 proof with:

```bash
python3 gates/gateway-sdk-primary/run_m4.py --json
```

The historical M4 gate blocks non-loopback egress and retains its original
installed-stock proof. The current default-distributable proof is:

```bash
PIP_NO_INDEX=1 python3 gates/gateway-sdk-primary/run_decision020.py
```

It installs the built default wheel outside the checkout, requires `pip check`
clean with stock Inference, Gateway SDK, and dotenv present, validates the exact
recovered authored workflow, and executes one recorded local T1 equivalent. It makes
no live discovery, paid/model request, `.env` read, wallet/account change,
publication, browser action, or remote-runner call.
