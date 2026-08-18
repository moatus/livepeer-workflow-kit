# Gateway SDK Primary M0 Impact Map

Audit date: 2026-08-15. Scope: M0 baseline audit and sanitized SDK evidence
only. This inventory was taken against the existing dirty
`livepeer-workflow-kit` worktree; none of the pre-existing surfaces below were
rewritten for M0.

## Environment and SDK baseline

| Surface | Current fact | M0 impact |
|---|---|---|
| Local interpreter | CPython 3.12.3 (`/usr/bin/python3`) | Truthful runtime for local M0 tests. |
| Installed distribution | The system interpreter has no SDK distribution. For M0 validation only, the official local checkout was built and installed into isolated `/tmp` target storage as `livepeer-gateway==1.0.0`; no repository/package metadata changed. | The inspector confirmed `requires-python >=3.12`, every required public symbol, and composite-token parsing without emitting values. Permanent dependency policy remains M1. |
| Official SDK checkout | `../livepeer-python-gateway`, version 1.0.0, `requires-python >=3.12`; public exports include `parse_token`, `discover_runners`, `runner_selector`, `call_runner`, `reserve_session`, `LiveRunnerCallResult`, `LiveRunnerInstance`, and `LiveRunnerSession` | Read-only reference only. The SDK repo has an unrelated deleted `.github/CODEOWNERS`; M0 did not edit it. |
| Historical canary | SDK 1.0.0/Python 3.12, 9 runners, `vllm/qwen3-coder-30b`, single-shot, one completion token, provider request complete | Imported from the governing integration spec with safe hashes and explicit scope limits. No repeat call was made. |
| Current read-only discovery | At `2026-08-16T01:19:04.689620Z`, SDK discovery returned two `vllm/qwen3-coder-30b` single-shot candidates at `50235229712 wei/seconds`. | Only safe application/mode/price fields and URL identity hashes were retained. No candidate was selected or called. |

## Product surface inventory

| Area | Exact current surface | Gap/owner after M0 |
|---|---|---|
| Gateway configuration | `livepeer_roboflow/capabilities/adapters.py`: `GatewaySDKConfig` accepts decomposed signer URL/headers, optional discovery URL, and orchestrators. It has no composite-token path and no separate discovery-header field. | Composite-token precedence, trust separation, Python/dependency policy, and `doctor` states belong to M1. |
| Gateway transport | `GatewaySDKSessionTransport` probes `reserve_session`/`call_runner`, reserves every request, passes a session to `call_runner`, and probes generic close/disconnect/release methods. | These are the documented pre-1.0 mismatches. Single-shot/reserved transport replacement and `aclose()` ownership belong to M2. |
| CLI | `livepeer_roboflow/cli.py` exposes stable `capabilities`, `search`, `build`, `validate`, `run`, and pack-scoped `doctor`. `doctor --provider gateway_sdk` only validates decomposed signer configuration and never performs SDK-native discovery. | M0 adds only `scripts/probe_gateway_sdk.py`; product CLI integration remains M1+. |
| Capability catalog | `livepeer_roboflow/capabilities/registry.py` merges local/LOC/Foundation task metadata and reports `gateway_sdk` availability from decomposed signer presence. | Safe SDK route merging and text-completion discovery remain M3/M4. |
| Blocks | Existing task-named media blocks live in `roboflow_livepeer_blocks/task_blocks.py` and `image_blocks.py`; there is no `roboflow_livepeer_blocks/livepeer_text_completion@v1` block. | Text completion profile/block are M3/M4 and were not added. |
| Authoring | `roboflow_livepeer_blocks/authoring.py` contains the generic `WorkflowBuilder`, structural validation, and stock-Roboflow validation hook. | No SDK/payment node exists, correctly; canary catalog/golden/arbitrary-workflow execution remain M4. |
| Evidence | Phase 2 uses `scripts/run_phase2_provider_evidence.py` and `gates/phase-2/evidence/capability-provider-parity.json`; its live `gateway_sdk` parity remains blocked and its injected transport evidence is not SDK 1.0 integration proof. | M0 evidence is isolated under `gates/gateway-sdk-primary/` and cannot satisfy Phase 2. |
| Tests | Existing `tests/test_capability_adapters.py` and `tests/test_phase2_provider_evidence.py` exercise injected pre-1.0 adapter behavior and secret redaction. | `tests/test_gateway_sdk_m0.py` covers local SDK inspection, no-call discovery, paid-mode guards, deterministic evidence import, schema, and recursive secret rejection. |
| Packaging | `pyproject.toml` advertises Python `>=3.10`; the `gateway` extra is unpinned and also installs `livepeer-gateway-client`. | The honest Python/dependency policy is explicitly deferred to M1. |

## M0 additions and boundaries

- `scripts/probe_gateway_sdk.py` defaults to local-only inspection. It does not
  read `.env`. `--discover` is explicit and creates only a selector/candidate
  inventory; it never calls `cursor.next()`. URLs are represented only by
  SHA-256 identity hashes.
- `gates/gateway-sdk-primary/evidence/m0-sdk-inspection.json` preserves the
  explicit read-only discovery with the matching
  `schemas/evidence/gateway_sdk_inspection.v1.json` contract. It records zero
  application requests and zero paid operations.
- The separate `--paid-canary` mode requires the exact acknowledgement,
  canonical application, and a positive ceiling no greater than $0.01. It is
  never selected by tests or default inspection. M0 did not execute it.
- `scripts/import_gateway_sdk_canary_evidence.py` is network-free, rejects any
  unknown source field, validates the exact facts recorded in the spec, and
  persists hashes instead of prompt/result text or provider objects.
- The historical record lacks an exact capture timestamp, per-operation
  pre-network spend confirmation, and safe runner/orchestrator hashes. Evidence
  keeps those values null/false with explicit status instead of inventing them.
- The evidence classification is
  `functional_sdk_transport_evidence`. It is not Workflow Kit provider proof,
  a media or image-first proof, persistent-session cleanup proof, a Phase 2
  parity result, or a Decision 013-verifiable receipt.

## M0 validation references

- Sanitized source:
  `gates/gateway-sdk-primary/fixtures/prior-canary.sanitized.json`
- Durable evidence:
  `gates/gateway-sdk-primary/evidence/m0-sdk-canary.json`
- Read-only SDK evidence:
  `gates/gateway-sdk-primary/evidence/m0-sdk-inspection.json`
- Contract schemas: `schemas/evidence/gateway_sdk_canary.v1.json` and
  `schemas/evidence/gateway_sdk_inspection.v1.json`
- Reproducibility check:
  `python3 scripts/import_gateway_sdk_canary_evidence.py --check --json`
- Local inspector (no network):
  `python3 scripts/probe_gateway_sdk.py --json`
- Targeted tests: `python3 -m pytest -q tests/test_gateway_sdk_m0.py`

The durable validation fact IDs are `SDK-M0-ENV-001`,
`SDK-M0-DISCOVERY-001`, `SDK-M0-BOUNDS-001`,
`SDK-M0-LIFECYCLE-001`, `SDK-M0-SANITIZATION-001`, and
`SDK-M0-SCOPE-001`. The read-only inspection adds `SDK-M0-INSTALLED-001`,
`SDK-M0-READONLY-DISCOVERY-001`, and `SDK-M0-NO-EXECUTION-001`.
