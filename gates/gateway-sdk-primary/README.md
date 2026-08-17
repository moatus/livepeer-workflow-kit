# Gateway SDK Primary Milestone Evidence

This directory holds SDK-primary milestone evidence that is supplementary to
the cumulative product phase gates. It does not make Phase 2 or a later phase
green.

## M0

`fixtures/prior-canary.sanitized.json` is the strict allowlisted import source
for facts already recorded in the governing Gateway SDK integration spec.
`evidence/m0-sdk-canary.json` is its minimized deterministic derivative.
`evidence/m0-sdk-inspection.json` is a separate live, read-only discovery
record: it contains safe SDK/Python/config presence, application/mode/price,
and hashed runner/orchestrator identities only. It records no application
request and no paid operation.

Validate it without network access or paid work:

```bash
python3 scripts/import_gateway_sdk_canary_evidence.py --check --json
python3 -m pytest -q tests/test_gateway_sdk_m0.py
```

The evidence is only `functional_sdk_transport_evidence`. The prior call did
not traverse Workflow Kit, did not run a Roboflow block/workflow, did not prove
media or image-first vision, did not retain/close a persistent session, and
did not produce a Decision 013-verifiable receipt.

The local SDK inspector is also non-networked by default:

```bash
python3 scripts/probe_gateway_sdk.py --json
```

Read-only discovery requires `--discover`. The separately guarded
`--paid-canary` mode is not part of ordinary tests and must not be used without
fresh human authorization and account/budget review.

## M1

M1 sets the kit/plugin floor to Python 3.11 and marks only the `gateway` extra
for Python 3.12+, matching `livepeer-gateway` 1.x metadata. On Python 3.11 the
kit metadata is installable but `gateway_sdk` reports `unsupported_python` and
is not advertised as configured. Python 3.10 is outside the kit metadata.

A Python 3.11.15 interpreter was available outside the default system path.
The rebuilt wheel was installed into a clean target and proved both kit and
CLI imports plus the `version` command. The same target proved `gateway_sdk`
is `externally_blocked` with actionable `unsupported_python`. A separate
Python 3.11 grammar simulation remains supplementary. A Python 3.12 clean
target proves installed kit/CLI and official SDK imports.

Run the non-networked milestone gate:

```bash
python3 gates/gateway-sdk-primary/run_m1.py --json
```

The gate resolves the validation fact IDs in
`evidence/m1-validation.json`. The proportional Python 3.12 local-SDK
clean-install record is `evidence/m1-clean-install.json`; it binds the rebuilt
plugin/wheel hashes, official SDK 1.0.0 metadata, synthetic public-token parse,
and local-only doctor result. It records package-index access used solely to
obtain build/runtime dependencies, while Livepeer discovery, applications,
payments, and credentials remained untouched. The gate runs M1 contract tests and checks wheel/plugin
policy, token/decomposed configuration, trust boundaries, conflict behavior,
optional empty composite-token signer headers, nested/list/hyphenated protected
invocation options, signer-origin discovery routing, redaction, and doctor
states. SDK/Python availability blockers take precedence over absent config.
It does not read `.env`, contact discovery,
select a runner, start an application request, or make a paid operation.

The product diagnostic is also local by default:

```bash
python3 -m livepeer_roboflow doctor --provider gateway_sdk --json
```

Only `--network-discovery` opts into read-only SDK discovery. Even then doctor
does not call `cursor.next()`, reserve a session, or start payment.

The official SDK behavior without an explicit discovery URL is narrowly
tested with a local fake protocol response: it derives the signer-origin
`/discover-orchestrators` route and sends signer headers only there. An
independent discovery URL receives only separately configured discovery
headers, and applications never receive signer headers from doctor.

Two independent-review findings remain explicitly outside this focused M1
correction: pre-existing Roboflow `sys.path` pollution and stale/vacuous
plugin-loader tests. They are not altered or presented as M1 proof. At M1
acceptance the call/session rewrite remained open; the separately gated M2
implementation below does not retroactively change M1 evidence.

## M2

M2 replaces that transport with the official SDK 1.x public runner types and
methods. Single-shot and fixed-price reserved-session state machines are
distinct; single-shot has no reservation/cleanup claim, while every retained
`LiveRunnerSession` terminal path awaits `session.aclose()` exactly once.
Discovery mode/price and an explicit comparable wei budget fail closed before
execution. Product retries and provider fallback are zero.

Run the local/loopback milestone gate under Python 3.12 with
`livepeer-gateway==1.0.0` and its declared dependencies installed:

```bash
python3 gates/gateway-sdk-primary/run_m2.py --json
```

`tests/test_gateway_sdk_m2.py` uses the real SDK against ephemeral 127.0.0.1
discovery, signer, runner, application, payment-fixture, and cleanup routes. The
402 material is inert test data and no actual payment/account/wallet operation
occurs. Its payment classifier distinguishes a challenge manifest from an
ordinary returned reservation ID by comparing the public result `session_id`
with the defensively normalized JSON `data["session_id"]`; `payment_session`
remains independently sufficient. The M2 gate also invokes the accepted Phase
2 producer's offline parity function directly through the Decision-003-only
injected compatibility boundary and runs the Phase 1 LOC paid importer suite.
Safe facts are in `evidence/m2-validation.json`.

Runner/application control-shaped fields never merge into trusted gateway
metadata or session state. They remain available only below
`data.non_authoritative_runner_claims`; the provider-derived values are applied
last. The executable gate also reruns its documented command in a scrubbed
clean shell and requires direct Phase 2 offline parity there.

The one focused residual blocker is
`sdk_reserved_metered_primitive_unavailable`: SDK 1.0 has no single primitive
that can publicly bind an
exact discovered metered candidate, a zero additional-challenge bound, and
session-owned ongoing funding at once. Public `LivePaymentSession` and
`run_payments()` pieces could be product-composed, but M2 stops before
reservation instead of defining a new lifecycle or using private fields. The
prepared issue/patch proposal is not published. No Decision 014 is created in
M2; it is required before M6 only if product-owned metered funding is deferred.
See `docs/operations/gateway-sdk-provider-core.md`.

## M3

M3 adds only the direct provider-neutral `text.completion` canary. A reviewed
application contract binds `vllm/qwen3-coder-30b` to the exact non-streaming
OpenAI chat-completion JSON shape already used by the authoritative historical
SDK canary. No application is admitted by model-name guessing. The profile
defaults to one output token and enforces the finite bounds documented in
`docs/operations/gateway-sdk-text-completion-canary.md`.

Run the clean-shell local gate under Python 3.12 with the official SDK 1.0:

```bash
python3 gates/gateway-sdk-primary/run_m3.py --json
```

The gate runs T0 recorded/stub and real-SDK ephemeral-loopback T1 coverage,
binds source/package hashes to `evidence/m3-validation.json`, confirms the
then-future `livepeer_text_completion@v1` discriminator was not registered, and
regresses M2, M1, and M0. That historical milestone-boundary assertion is
superseded by M4; the adapter/profile/security contracts remain regressions. It
never reads `.env`, contacts external discovery or an application, pays,
starts a model, mutates a wallet/account, or performs browser/package-index
activity.

## M4

M4 registers exactly one `livepeer_text_completion@v1` block, adds the builder
method and `text-completion-single-block` golden, and extends the stable
`livepeer.cli.v1` `run --workflow` surface. The finite runtime validates graph,
selectors, declared JSON inputs, provider equality, and the cost ceiling before
adapter construction. It persists the safe result, events, status, metadata,
artifact manifest, search index, and deterministic workflow/input/result
hashes.

```bash
python3 gates/gateway-sdk-primary/run_m4.py --json
```

The gate is T0/T1-only and offline. It rebuilds source, wheel, and plugin
artifacts with `PIP_NO_INDEX=1`, uses a temporary installed stock Roboflow
distribution outside any checkout for one recorded operation, blocks
non-loopback sockets, and runs cumulative M0-M4 plus the canonical suite. It
does not read `.env` or perform live discovery, paid/model work, wallet/account
mutation, publication, browser, or remote-runner activity. M5 is absent.
